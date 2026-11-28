#
# backend.py
#
# Provides the UTGPT Python bridge for model discovery, storage checks, model
# downloads, and llama.cpp inference streaming through PyOtherSide events.
#

import os
import subprocess
import threading
import socket
import urllib.request
import urllib.error
import urllib.parse
import platform
import tarfile
import io
import time
import sys
import sqlite3
import signal
import atexit
import ctypes
import ctypes.util
import json
import shutil
import re
import ast
import operator as op
import datetime
from contextlib import contextmanager
from html.parser import HTMLParser

def _setup_bundled_dependencies():
    try:
        from PIL import Image
        return
    except ImportError:
        pass
    machine = platform.machine().lower()
    arch = "aarch64" if ("aarch64" in machine or "arm64" in machine) else "x86_64"
    candidates = [
        os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets", "cactus", arch),
        f"/opt/click.ubuntu.com/utgpt.surajyadav/current/assets/cactus/{arch}",
    ]
    for c in candidates:
        if os.path.isdir(c) and os.path.isdir(os.path.join(c, "PIL")) and c not in sys.path:
            sys.path.insert(0, c)
            break

_setup_bundled_dependencies()

try:
    from . import mirage_vision
except (ImportError, ValueError):
    try:
        import mirage_vision
    except ImportError:
        mirage_vision = None


def get_image_perception(image_path, vision_enabled=True):
    if mirage_vision and vision_enabled:
        return mirage_vision.get_image_perception(image_path, vision_enabled=vision_enabled)
    return ""


def format_visual_observation(perception_data):
    if mirage_vision:
        return mirage_vision.format_visual_observation(perception_data)
    return ""


def get_mirage_status():
    if mirage_vision:
        return mirage_vision.get_mirage_status()
    return {
        "status": "not_downloaded",
        "progress": 0,
        "error": "Mirage vision module unavailable",
        "downloaded": False,
        "size_mb": 0.0
    }


def start_mirage_download():
    if mirage_vision:
        return mirage_vision.start_mirage_download()
    return False


def delete_mirage_model():
    if mirage_vision:
        return mirage_vision.delete_mirage_model()
    return False


DEBUG_MODE = os.environ.get("UTGPT_DEBUG", "").lower() in ("1", "true", "yes")

def log_debug(msg):
    if DEBUG_MODE:
        print("UTGPT_LOG [DEBUG]: {0}".format(msg), file=sys.stderr, flush=True)

def log_info(msg):
    print("UTGPT_LOG [INFO]: {0}".format(msg), file=sys.stderr, flush=True)

def log_error(msg):
    print("UTGPT_LOG [ERROR]: {0}".format(msg), file=sys.stderr, flush=True)

def _preexec_set_pdeathsig():
    if sys.platform.startswith("linux"):
        try:
            libc_name = ctypes.util.find_library("c") or "libc.so.6"
            libc = ctypes.CDLL(libc_name)
            libc.prctl(1, signal.SIGTERM)
        except Exception:
            pass

def _urlopen(req, timeout=60):
    return urllib.request.urlopen(req, timeout=timeout)


def _clean_ddg_url(url):
    if not url:
        return ""
    try:
        if "uddg=" in url:
            parsed = urllib.parse.urlsplit(url)
            query = parsed.query
            if not query and "?" in url:
                query = url.split("?", 1)[1]
            params = urllib.parse.parse_qs(query)
            if "uddg" in params and params["uddg"]:
                return params["uddg"][0]
    except Exception:
        pass
    return url


class DDGLiteParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.results = []
        self.current_result = {}
        self.in_snippet = False
        self.in_link = False
        self.accumulated_text = []

    def handle_starttag(self, tag, attrs):
        attrs_dict = dict(attrs)
        if tag == "a" and attrs_dict.get("class") == "result-link":
            self.in_link = True
            raw_url = attrs_dict.get("href", "")
            self.current_result = {"url": _clean_ddg_url(raw_url)}
            self.accumulated_text = []
        elif tag == "td" and attrs_dict.get("class") == "result-snippet":
            self.in_snippet = True
            self.accumulated_text = []

    def handle_endtag(self, tag):
        if tag == "a" and self.in_link:
            self.in_link = False
            self.current_result["title"] = "".join(self.accumulated_text).strip()
        elif tag == "td" and self.in_snippet:
            self.in_snippet = False
            self.current_result["snippet"] = "".join(self.accumulated_text).strip()
            if "title" in self.current_result and self.current_result["title"]:
                self.results.append(self.current_result)
                self.current_result = {}

    def handle_data(self, data):
        if self.in_link or self.in_snippet:
            self.accumulated_text.append(data)


WEB_SEARCH_CACHE = {}
WEB_SEARCH_CACHE_TTL = 1800.0
WEB_SEARCH_TIMEOUT = 3.5
WEB_SEARCH_CACHE_LOCK = threading.Lock()


def clean_search_query(query):
    """
    Distills conversational user queries into clean, keyword-focused search strings.
    """
    if not query:
        return ""
    q = query.strip()
    patterns = [
        r"^(please\s+)?(can|could|would)\s+you\s+(please\s+)?(tell\s+me(\s+about)?|check(\s+for)?|search(\s+the\s+web)?(\s+for)?|find(\s+out)?|look\s+up)\s+",
        r"^(please\s+)?(tell\s+me(\s+about)?|search(\s+for|\s+the\s+web\s+for)?|look\s+up|find)\s+",
        r"^(hey\s+|hi\s+|hello\s+)?(can\s+you\s+)?(what\s+is|what\s+are|who\s+is|where\s+is)\s+",
    ]
    for p in patterns:
        q = re.sub(p, "", q, flags=re.IGNORECASE).strip()
    q = re.sub(r"[?!.]+$", "", q).strip()
    return q if len(q) >= 2 else query.strip()


MATH_OPS = {
    ast.Add: op.add,
    ast.Sub: op.sub,
    ast.Mult: op.mul,
    ast.Div: op.truediv,
    ast.FloorDiv: op.floordiv,
    ast.Mod: op.mod,
    ast.Pow: op.pow,
    ast.USub: op.neg,
    ast.UAdd: op.pos,
}


def _eval_math_ast(node):
    if isinstance(node, ast.Expression):
        return _eval_math_ast(node.body)
    elif isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    elif isinstance(node, ast.BinOp):
        if type(node.op) not in MATH_OPS:
            raise ValueError("Unsupported operation")
        left = _eval_math_ast(node.left)
        right = _eval_math_ast(node.right)
        if isinstance(node.op, ast.Pow) and (abs(right) > 100 or abs(left) > 10000):
            raise ValueError("Exponent too large")
        if isinstance(node.op, (ast.Div, ast.FloorDiv, ast.Mod)) and right == 0:
            raise ZeroDivisionError("Division by zero")
        return MATH_OPS[type(node.op)](left, right)
    elif isinstance(node, ast.UnaryOp):
        if type(node.op) not in MATH_OPS:
            raise ValueError("Unsupported operation")
        return MATH_OPS[type(node.op)](_eval_math_ast(node.operand))
    raise ValueError("Unsupported AST node")


def evaluate_math_expression(query):
    """
    Safely calculates simple mathematical expressions locally without invoking LLM or network.
    Returns structured card dict or None.
    """
    if not query:
        return None
    q = query.strip()
    q_stripped = re.sub(
        r'^(please\s+)?(can\s+you\s+)?(calculate|solve|evaluate|compute|what\s+is)\s+',
        '', q, flags=re.IGNORECASE
    ).strip()
    q_stripped = re.sub(r'[\?!=]+$', '', q_stripped).strip()

    expr = q_stripped.replace('^', '**').replace('×', '*').replace('÷', '/')
    expr = re.sub(r'(\d)\s*[xX]\s*(\d)', r'\1 * \2', expr)

    if not re.search(r'\d', expr) or not re.search(r'[\+\-\*\/\%]', expr):
        return None
    if not re.fullmatch(r'[\d\.\+\-\*\/\%\(\)\s]+', expr):
        return None

    try:
        tree = ast.parse(expr, mode='eval')
        val = _eval_math_ast(tree)
        if isinstance(val, float) and val.is_integer():
            val = int(val)
        elif isinstance(val, float):
            val = round(val, 6)
        return {
            "title": "Calculator Result",
            "snippet": "{0} = {1}".format(q_stripped, val),
            "url": "local://calculator"
        }
    except Exception:
        return None


def evaluate_datetime_query(query):
    """
    Answers system time, date, day of week, and year queries deterministically offline.
    """
    if not query:
        return None
    q = query.strip().lower()
    q_clean = re.sub(r'[\?!.,]+$', '', q).strip()

    time_match = re.search(
        r'\b(current\s+time|what\s+time\s+is\s+it|what\s+is\s+the\s+time|time\s+right\s+now)\b',
        q_clean
    )
    date_match = re.search(
        r'\b(current\s+date|what\s+is\s+the\s+date|what\s+is\s+today\'?s?\s+date|today\'?s?\s+date|date\s+today|what\s+day\s+is\s+(it|today)|day\s+of\s+the\s+week)\b',
        q_clean
    )
    year_match = re.search(
        r'\b(current\s+year|what\s+year\s+is\s+(it|this))\b',
        q_clean
    )

    if not (time_match or date_match or year_match):
        return None

    now = datetime.datetime.now()
    if time_match and not date_match:
        return {
            "title": "Current Local Time",
            "snippet": "The current local time is {0} ({1}).".format(
                now.strftime("%I:%M %p").lstrip("0"), now.strftime("%H:%M:%S")
            ),
            "url": "local://time"
        }
    elif year_match and not date_match and not time_match:
        return {
            "title": "Current Year",
            "snippet": "The current year is {0}.".format(now.year),
            "url": "local://date"
        }
    else:
        return {
            "title": "Current Local Date and Time",
            "snippet": "Today is {0}. The current local time is {1}.".format(
                now.strftime("%A, %B %d, %Y"), now.strftime("%I:%M %p").lstrip("0")
            ),
            "url": "local://datetime"
        }


def extract_weather_location(query):
    """
    Extracts a city or location name from a weather inquiry if present.
    Returns the cleaned location string or None if not a location-specific weather query.
    """
    if not query:
        return None
    q = query.strip()
    q_clean = re.sub(r'[\?\.!,]+$', '', q).strip()

    q_clean = re.sub(
        r'^(please\s+)?(can|could|would)\s+you\s+(please\s+)?(tell\s+me(\s+about)?|check(\s+for)?|give\s+me|find(\s+out)?|look\s+up)\s+',
        '', q_clean, flags=re.IGNORECASE
    ).strip()
    q_clean = re.sub(
        r'^(please\s+)?(tell\s+me(\s+about)?|check(\s+for)?|give\s+me|look\s+up|find)\s+',
        '', q_clean, flags=re.IGNORECASE
    ).strip()

    patterns = [
        r'^(?:what(?:\'s| is)\s+(?:the\s+)?|the\s+)?(?:current\s+)?(?:weather|temperature|forecast|conditions?)(?:\s+(?:forecast|report|info))?\s+(?:in|for|at|of)\s+([a-zA-Z\s\.\,\-]+?)(?:\s+(?:today|tomorrow|this week|right now|currently|tonight))?$',
        r'^(?:how(?:\'s| is)\s+(?:the\s+)?)?(?:weather|temperature)\s+(?:in|for|at|of)\s+([a-zA-Z\s\.\,\-]+?)(?:\s+(?:today|tomorrow|this week|right now|currently|tonight))?$',
        r'^(?:is it\s+(?:raining|snowing|sunny|cloudy|hot|cold)\s+in)\s+([a-zA-Z\s\.\,\-]+?)(?:\s+(?:today|tomorrow|now|right now))?$',
        r'^weather\s+(?:in|for|at|of\s+)?([a-zA-Z\s\.\,\-]+?)(?:\s+(?:today|tomorrow|this week|right now|currently|tonight))?$',
        r'^temperature\s+(?:in|for|at|of)\s+([a-zA-Z\s\.\,\-]+?)(?:\s+(?:today|tomorrow|now|right now))?$',
    ]
    for p in patterns:
        m = re.search(p, q_clean, re.IGNORECASE)
        if m:
            loc = m.group(1).strip()
            loc = re.sub(r'\b(today|tomorrow|tonight|now|right now|currently|this week)\b', '', loc, flags=re.IGNORECASE).strip()
            if loc.lower() in ('a place', 'my area', 'here', 'there', 'the world', 'place'):
                return None
            if loc and len(loc) >= 2:
                return loc
    return None


def fetch_weather(location, timeout=WEB_SEARCH_TIMEOUT):
    """
    Fetches real-time weather data for a location using wttr.in JSON API.
    Returns a structured weather search result dict or None if unavailable.
    """
    if not location or not location.strip():
        return None
    loc_encoded = urllib.parse.quote(location.strip())
    url = "https://wttr.in/{0}?format=j1".format(loc_encoded)
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "curl/7.68.0"}
    )
    try:
        with _urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
            cur = data.get("current_condition", [{}])[0]
            if not cur:
                return None
            area_info = data.get("nearest_area", [{}])[0]
            area = area_info.get("areaName", [{}])[0].get("value", location)
            country = area_info.get("country", [{}])[0].get("value", "")
            desc = cur.get("weatherDesc", [{}])[0].get("value", "").strip()
            temp_c = cur.get("temp_C", "")
            temp_f = cur.get("temp_F", "")
            feels_c = cur.get("FeelsLikeC", "")
            feels_f = cur.get("FeelsLikeF", "")
            humidity = cur.get("humidity", "")
            wind_kmph = cur.get("windspeedKmph", "")
            wind_dir = cur.get("winddir16Point", "")

            today_weather = data.get("weather", [{}])[0]
            max_c = today_weather.get("maxtempC", "")
            min_c = today_weather.get("mintempC", "")
            max_f = today_weather.get("maxtempF", "")
            min_f = today_weather.get("mintempF", "")

            location_display = "{0}, {1}".format(area, country) if country and country != area else area

            snippet_parts = []
            if desc:
                snippet_parts.append("Conditions: {0}".format(desc))
            if temp_c:
                temp_str = "Temperature: {0}°C ({1}°F)".format(temp_c, temp_f) if temp_f else "Temperature: {0}°C".format(temp_c)
                snippet_parts.append(temp_str)
            if feels_c:
                feels_str = "Feels like: {0}°C ({1}°F)".format(feels_c, feels_f) if feels_f else "Feels like: {0}°C".format(feels_c)
                snippet_parts.append(feels_str)
            if humidity:
                snippet_parts.append("Humidity: {0}%".format(humidity))
            if wind_kmph:
                snippet_parts.append("Wind: {0} km/h {1}".format(wind_kmph, wind_dir).strip())
            if max_c and min_c:
                snippet_parts.append("Today's forecast: High {0}°C ({1}°F), Low {2}°C ({3}°F)".format(max_c, max_f, min_c, min_f))

            return {
                "title": "Live Weather: {0}".format(location_display),
                "snippet": ". ".join(snippet_parts) + ".",
                "url": "https://wttr.in/{0}".format(loc_encoded)
            }
    except Exception as e:
        log_error("Weather lookup failed for '{0}': {1}".format(location, e))
        return None


def extract_knowledge_topic(query):
    """
    Extracts conceptual or entity knowledge search subjects from a query if present.
    """
    if not query:
        return None
    q = query.strip()
    q_clean = re.sub(r'[\?!.,]+$', '', q).strip()

    if q_clean.lower().startswith('wiki:'):
        return q_clean[5:].strip()

    patterns = [
        r'^(?:who|what|where)\s+(?:is|was|were|are)\s+(?:the\s+)?([a-zA-Z0-9\s\.\,\-\'\"]+?)$',
        r'^(?:tell\s+me\s+about|explain|describe|define|meaning\s+of)\s+([a-zA-Z0-9\s\.\,\-\'\"]+?)$',
        r'^(?:the\s+)?(?:ceo|president|founder|capital|author|director|creator|inventor|speed|distance|definition)\s+of\s+([a-zA-Z0-9\s\.\,\-\'\"]+?)$',
        r'^(?:capital\s+of|history\s+of|biography\s+of)\s+([a-zA-Z0-9\s\.\,\-\'\"]+?)$',
    ]
    for p in patterns:
        m = re.search(p, q_clean, re.IGNORECASE)
        if m:
            if extract_weather_location(q_clean) or evaluate_datetime_query(q_clean) or evaluate_math_expression(q_clean):
                return None
            return q_clean
    return None


def fetch_wikipedia(topic, timeout=WEB_SEARCH_TIMEOUT):
    """
    Queries Wikipedia API for factual entity summaries.
    """
    if not topic or not topic.strip():
        return None
    topic_clean = topic.strip()
    encoded = urllib.parse.quote(topic_clean)
    url = "https://en.wikipedia.org/w/api.php?action=query&list=search&srsearch={0}&utf8=&format=json&srlimit=1".format(encoded)
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "UTGPT/1.0 (https://github.com/surajyadav/utgpt)"}
    )
    try:
        with _urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
            items = data.get("query", {}).get("search", [])
            if not items:
                return None
            title = items[0].get("title", "")
            raw_snippet = items[0].get("snippet", "")
            snippet = re.sub(r'<[^>]+>', '', raw_snippet)
            snippet = snippet.replace('&quot;', '"').replace('&#039;', "'").replace('&amp;', '&')
            snippet = " ".join(snippet.split())

            try:
                s_url = "https://en.wikipedia.org/api/rest_v1/page/summary/{0}".format(urllib.parse.quote(title))
                s_req = urllib.request.Request(s_url, headers={"User-Agent": "UTGPT/1.0"})
                with _urlopen(s_req, timeout=timeout) as s_resp:
                    s_data = json.loads(s_resp.read().decode("utf-8", errors="ignore"))
                    extract = s_data.get("extract", "")
                    if extract:
                        snippet = extract
            except Exception:
                pass

            return {
                "title": "Wikipedia: {0}".format(title),
                "snippet": snippet,
                "url": "https://en.wikipedia.org/wiki/{0}".format(urllib.parse.quote(title.replace(" ", "_")))
            }
    except Exception as e:
        log_error("Wikipedia lookup failed for '{0}': {1}".format(topic, e))
        return None


class GroundingProvider:
    name = "base"

    def can_handle(self, query):
        return True

    def resolve(self, query, timeout=WEB_SEARCH_TIMEOUT):
        return []


class LocalCalculatorProvider(GroundingProvider):
    name = "calculator"

    def can_handle(self, query):
        return evaluate_math_expression(query) is not None

    def resolve(self, query, timeout=WEB_SEARCH_TIMEOUT):
        res = evaluate_math_expression(query)
        return [res] if res else []


class LocalTimeDateProvider(GroundingProvider):
    name = "datetime"

    def can_handle(self, query):
        return evaluate_datetime_query(query) is not None

    def resolve(self, query, timeout=WEB_SEARCH_TIMEOUT):
        res = evaluate_datetime_query(query)
        return [res] if res else []


class WeatherProvider(GroundingProvider):
    name = "weather"

    def can_handle(self, query):
        return extract_weather_location(query) is not None

    def resolve(self, query, timeout=WEB_SEARCH_TIMEOUT):
        loc = extract_weather_location(query)
        if loc:
            card = fetch_weather(loc, timeout=timeout)
            if card:
                return [card]
        return []


class WikipediaKnowledgeProvider(GroundingProvider):
    name = "wikipedia"

    def can_handle(self, query):
        return extract_knowledge_topic(query) is not None

    def resolve(self, query, timeout=WEB_SEARCH_TIMEOUT):
        topic = extract_knowledge_topic(query)
        if topic:
            card = fetch_wikipedia(topic, timeout=timeout)
            if card:
                return [card]
        return []


class _PlainTextExtractor(HTMLParser):
    def __init__(self):
        super().__init__()
        self._skip = 0
        self.parts = []
        self.in_title = False
        self.title = ""

    def handle_starttag(self, tag, attrs):
        t = tag.lower()
        if t in ("script", "style", "noscript"):
            self._skip += 1
        elif t == "title":
            self.in_title = True

    def handle_endtag(self, tag):
        t = tag.lower()
        if t in ("script", "style", "noscript") and self._skip > 0:
            self._skip -= 1
        elif t == "title":
            self.in_title = False

    def handle_data(self, data):
        if self.in_title:
            self.title += data
        elif self._skip == 0 and data.strip():
            self.parts.append(data.strip())


class UrlReaderProvider(GroundingProvider):
    name = "url_reader"

    def can_handle(self, query):
        return bool(re.search(r"https?://[^\s<>\"']+", query or ""))

    def resolve(self, query, timeout=WEB_SEARCH_TIMEOUT):
        match = re.search(r"https?://[^\s<>\"']+", query or "")
        if not match:
            return []
        url = match.group(0).rstrip(".,);")
        req = urllib.request.Request(url, headers={"User-Agent": "UTGPT/0.1"})
        try:
            with _urlopen(req, timeout=timeout) as resp:
                raw = resp.read(262144).decode("utf-8", errors="ignore")
        except Exception as e:
            log_error("URL fetch failed for '{0}': {1}".format(url, e))
            return []
        # ponytail: strips HTML tags directly via stdlib; swap for readability if article extraction is needed
        parser = _PlainTextExtractor()
        parser.feed(raw)
        text = re.sub(r"\s+", " ", " ".join(parser.parts)).strip()[:2500]
        if not text:
            return []
        return [{"title": parser.title.strip() or url, "snippet": text, "url": url}]


class DuckDuckGoLiteProvider(GroundingProvider):
    name = "ddg_lite"

    def can_handle(self, query):
        return True

    def resolve(self, query, timeout=WEB_SEARCH_TIMEOUT):
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        }
        url = "https://lite.duckduckgo.com/lite/"
        data = urllib.parse.urlencode({"q": query}).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=headers)
        try:
            with _urlopen(req, timeout=timeout) as response:
                html = response.read().decode("utf-8", errors="ignore")
                parser = DDGLiteParser()
                parser.feed(html)
                return parser.results
        except Exception as e:
            log_error("Web search failed for query '{0}': {1}".format(query, e))
            return []


class RetrievalPipeline:
    def __init__(self, providers=None):
        if providers is None:
            self.providers = [
                LocalCalculatorProvider(),
                LocalTimeDateProvider(),
                WeatherProvider(),
                WikipediaKnowledgeProvider(),
                UrlReaderProvider(),
                DuckDuckGoLiteProvider(),
            ]
        else:
            self.providers = list(providers)

    def register_provider(self, provider, index=None):
        if index is None:
            self.providers.append(provider)
        else:
            self.providers.insert(index, provider)

    def resolve(self, query, num_results=3, timeout=WEB_SEARCH_TIMEOUT):
        clean_q = clean_search_query(query)
        if not clean_q:
            return []

        results = []
        for provider in self.providers:
            if not provider.can_handle(clean_q):
                continue
            try:
                items = provider.resolve(clean_q, timeout=timeout)
                if items:
                    for item in items:
                        if not any(r.get("url") == item.get("url") for r in results):
                            results.append(item)
                        if len(results) >= num_results:
                            return results[:num_results]
                    if provider.name != "ddg_lite":
                        return results[:num_results]
            except Exception as e:
                log_error("Provider '{0}' failed for query '{1}': {2}".format(provider.name, clean_q, e))

        return results[:num_results]


DEFAULT_RETRIEVAL_PIPELINE = RetrievalPipeline()


def search_web(query, num_results=3, pipeline=None):
    """
    Queries the multi-tiered retrieval pipeline, returning structured grounding cards.
    Tier 0: Local deterministic tools (math, datetime)
    Tier 1: Knowledge and domain APIs (weather, Wikipedia)
    Tier 2: Privacy-focused DuckDuckGo Lite search snippets

    Results are cached in memory (30 min TTL) so repeat questions answer instantly.
    """
    cache_key = (query or "").strip().lower()
    now = time.time()
    with WEB_SEARCH_CACHE_LOCK:
        cached = WEB_SEARCH_CACHE.get(cache_key)
        if cached and now - cached[0] < WEB_SEARCH_CACHE_TTL:
            return [dict(item) for item in cached[1][:num_results]]

    active_pipeline = pipeline or DEFAULT_RETRIEVAL_PIPELINE
    results = active_pipeline.resolve(query, num_results=num_results, timeout=WEB_SEARCH_TIMEOUT)

    if results:
        with WEB_SEARCH_CACHE_LOCK:
            if len(WEB_SEARCH_CACHE) > 200:
                WEB_SEARCH_CACHE.clear()
            WEB_SEARCH_CACHE[cache_key] = (now, results)
        return [dict(item) for item in results[:num_results]]

    return []


ACTIVE_DOWNLOADS = {}
DOWNLOADS_LOCK = threading.Lock()

try:
    import pyotherside
except ImportError:  # pragma: no cover - only unavailable outside the app runtime
    pyotherside = None


APP_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
MODELS_DIR = os.path.expanduser("~/.local/share/utgpt.surajyadav/models")
PROMPT_CACHE_DIR = os.path.expanduser("~/.local/share/utgpt.surajyadav/prompt_cache")
LLAMA_CLI_PATH_BUNDLED = os.path.join(APP_DIR, "assets", "llama-cli")
LLAMA_CLI_PATH_WRITABLE = os.path.join(MODELS_DIR, "llama-cli")
LLAMA_COMPLETION_PATH_BUNDLED = os.path.join(APP_DIR, "assets", "llama-completion")
LLAMA_COMPLETION_PATH_WRITABLE = os.path.join(MODELS_DIR, "llama-completion")
LLAMA_SERVER_PATH_BUNDLED = os.path.join(APP_DIR, "assets", "llama-server")
LLAMA_SERVER_PATH_WRITABLE = os.path.join(MODELS_DIR, "llama-server")

MAX_HISTORY_MESSAGES = 20
MAX_HISTORY_CHARS = 6000
SAVER_HISTORY_MESSAGES = 12
SAVER_HISTORY_CHARS = 4000
SAVER_THREADS = 2
SAVER_MAX_CTX = 1024
SAVER_MAX_TOKENS = 256


def _build_llama_env():
    env = os.environ.copy()
    ld_library_paths = [os.path.join(APP_DIR, "assets"), MODELS_DIR]
    if "LD_LIBRARY_PATH" in env and env["LD_LIBRARY_PATH"]:
        env["LD_LIBRARY_PATH"] = os.path.pathsep.join(ld_library_paths + [env["LD_LIBRARY_PATH"]])
    else:
        env["LD_LIBRARY_PATH"] = os.path.pathsep.join(ld_library_paths)
    return env


def is_binary_working(path):
    if not os.path.exists(path):
        return False
    try:
        env = _build_llama_env()
        res = subprocess.run([path, "-h"], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=2)
        if res.returncode != 0:
            log_error("Binary check failed for {0} with return code {1}. Stderr: {2}".format(path, res.returncode, res.stderr))
            return False
        return True
    except Exception as e:
        log_error("Exception in is_binary_working for {0}: {1}".format(path, e))
        return False

def get_llama_cli_path():
    if is_binary_working(LLAMA_CLI_PATH_BUNDLED):
        return LLAMA_CLI_PATH_BUNDLED
    return LLAMA_CLI_PATH_WRITABLE

def get_llama_completion_path():
    if is_binary_working(LLAMA_COMPLETION_PATH_BUNDLED):
        return LLAMA_COMPLETION_PATH_BUNDLED
    return LLAMA_COMPLETION_PATH_WRITABLE

def get_llama_server_path():
    if is_binary_working(LLAMA_SERVER_PATH_BUNDLED):
        return LLAMA_SERVER_PATH_BUNDLED
    return LLAMA_SERVER_PATH_WRITABLE

DOWNLOAD_CHUNK_SIZE = 64 * 1024
INFERENCE_LOCK = threading.Lock()
ACTIVE_PROCESSES = set()
ACTIVE_TOKENS = set()

MODELS_JSON_PATH = os.path.join(APP_DIR, "assets", "models.json")


def _load_default_catalog():
    if os.path.isfile(MODELS_JSON_PATH):
        try:
            with open(MODELS_JSON_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            log_error("Failed to load models.json: {0}".format(e))
    return []


DEFAULT_CATALOG = _load_default_catalog()

def get_total_ram_gb():
    try:
        return (os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")) / (1024.0 ** 3)
    except Exception:
        pass
    try:
        with open("/proc/meminfo", "r") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    mem_kb = int(line.split()[1])
                    return mem_kb / (1024.0 * 1024.0)
    except Exception:
        pass
    return 4.0

def get_model_compatibility(size_str, ram_gb):
    try:
        size_str = size_str.lower().replace("~", "").strip()
        if "gb" in size_str:
            size_gb = float(size_str.split("gb")[0].strip())
        elif "mb" in size_str:
            size_gb = float(size_str.split("mb")[0].strip()) / 1024.0
        else:
            size_gb = 1.5
    except Exception:
        size_gb = 1.5

    if ram_gb <= 2.2:
        if size_gb <= 0.45:
            return "green"
        elif size_gb <= 0.75:
            return "yellow"
        else:
            return "red"
    elif ram_gb <= 3.1:
        if size_gb <= 0.6:
            return "green"
        elif size_gb <= 1.2:
            return "yellow"
        else:
            return "red"
    elif ram_gb <= 4.2:
        if size_gb <= 1.1:
            return "green"
        elif size_gb <= 1.8:
            return "yellow"
        else:
            return "red"
    else:
        if size_gb <= 1.8:
            return "green"
        elif size_gb <= 2.5:
            return "yellow"
        else:
            return "red"

def _merge_default_catalog(items):
    merged = [item.copy() for item in items if isinstance(item, dict)]
    seen = {str(item.get("filename", "")).lower() for item in merged if item.get("filename")}
    missing = [
        item.copy()
        for item in DEFAULT_CATALOG
        if str(item.get("filename", "")).lower() not in seen
    ]
    return missing + merged


def fetch_model_catalog():
    """
    Returns the locally cached catalog merged with DEFAULT_CATALOG.
    Starts a background thread to fetch the latest catalog from GitHub.
    """
    ram_gb = get_total_ram_gb()
    cache_path = os.path.join(MODELS_DIR, "catalog.json")
    catalog_data = []

    if os.path.exists(cache_path):
        try:
            with open(cache_path, "r", encoding="utf-8") as f:
                catalog_data = json.load(f)
        except Exception as e:
            log_error("Failed to load cached catalog: " + str(e))

    if not isinstance(catalog_data, list) or len(catalog_data) == 0:
        catalog_data = [item.copy() for item in DEFAULT_CATALOG]
    else:
        catalog_data = _merge_default_catalog(catalog_data)

    # Process compatibility for the immediate return
    for item in catalog_data:
        size_str = item.get("size", "1.5 GB")
        compat = get_model_compatibility(size_str, ram_gb)
        item["compatibility"] = compat
        if compat == "green":
            item["compatibilityText"] = "Highly Recommended"
        elif compat == "yellow":
            item["compatibilityText"] = "Runs Fine"
        else:
            item["compatibilityText"] = "Heavy (May lag/crash)"

    # Spawn background thread to fetch from Github without blocking PyOtherSide
    threading.Thread(target=_bg_fetch_catalog, args=(ram_gb,), daemon=True).start()

    return catalog_data


def _bg_fetch_catalog(ram_gb):
    """
    Background worker thread to pull model catalog from github,
    save it locally, and send a PyOtherSide event to refresh the UI.
    """
    url = "https://raw.githubusercontent.com/suraj-yadav0/utgpt/main/assets/models.json"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "UTGPT/0.1"})
        with _urlopen(req, timeout=10) as response:
            data = json.loads(response.read().decode("utf-8"))
            if isinstance(data, list) and len(data) > 0:
                required_keys = {"name", "filename", "url"}
                if all(required_keys.issubset(item.keys()) for item in data):
                    data = _merge_default_catalog(data)
                    for item in data:
                        size_str = item.get("size", "1.5 GB")
                        compat = get_model_compatibility(size_str, ram_gb)
                        item["compatibility"] = compat
                        if compat == "green":
                            item["compatibilityText"] = "Highly Recommended"
                        elif compat == "yellow":
                            item["compatibilityText"] = "Runs Fine"
                        else:
                            item["compatibilityText"] = "Heavy (May lag/crash)"

                    _ensure_models_dir()
                    cache_path = os.path.join(MODELS_DIR, "catalog.json")
                    with open(cache_path, "w", encoding="utf-8") as f:
                        json.dump(data, f, indent=4)

                    if pyotherside:
                        pyotherside.send({"event": "catalog_updated", "payload": data})
                    log_info("Successfully updated remote model catalog and notified frontend.")
    except Exception as e:
        log_error("Failed to fetch remote model catalog in background: " + str(e))


def _ensure_models_dir():
    try:
        os.makedirs(MODELS_DIR, exist_ok=True)
    except OSError:
        pass
    return MODELS_DIR


def _ensure_prompt_cache_dir():
    if not os.path.exists(PROMPT_CACHE_DIR):
        try:
            os.makedirs(PROMPT_CACHE_DIR, exist_ok=True)
        except OSError:
            pass
    return PROMPT_CACHE_DIR


def _clear_session_prompt_cache(session_id):
    if not session_id:
        return
    try:
        cache_dir = _ensure_prompt_cache_dir()
        safe_session = re.sub(r'[^a-zA-Z0-9_-]', '_', str(session_id))
        prefix = "{0}_".format(safe_session)
        for name in os.listdir(cache_dir):
            if name.startswith(prefix) and name.endswith(".bin"):
                try:
                    os.remove(os.path.join(cache_dir, name))
                except OSError:
                    pass
    except Exception:
        pass


def _clear_all_prompt_cache():
    try:
        cache_dir = _ensure_prompt_cache_dir()
        for name in os.listdir(cache_dir):
            if name.endswith(".bin"):
                try:
                    os.remove(os.path.join(cache_dir, name))
                except OSError:
                    pass
    except Exception:
        pass


def _clear_model_prompt_cache(model_filename):
    if not model_filename:
        return
    try:
        cache_dir = _ensure_prompt_cache_dir()
        safe_model = re.sub(r'[^a-zA-Z0-9_-]', '_', os.path.splitext(os.path.basename(model_filename))[0])
        suffix = "_{0}.bin".format(safe_model)
        for name in os.listdir(cache_dir):
            if name.endswith(suffix):
                try:
                    os.remove(os.path.join(cache_dir, name))
                except OSError:
                    pass
    except Exception:
        pass


def _send_event(event_name, payload):
    if pyotherside is not None:
        pyotherside.send({"event": event_name, "payload": payload})


if mirage_vision and hasattr(mirage_vision, "set_event_callback"):
    mirage_vision.set_event_callback(_send_event)


def _emit_download_progress(callback_ref, name, filename, progress):
    if callable(callback_ref):
        callback_ref(progress)
        return
    if callback_ref:
        _send_event("download_progress", {
            "requestId": str(callback_ref),
            "name": name,
            "filename": filename,
            "progress": progress
        })


def _emit_download_complete(callback_ref, name, filename):
    if callback_ref and not callable(callback_ref):
        _send_event("download_complete", {
            "requestId": str(callback_ref),
            "name": name,
            "filename": filename
        })


def _emit_download_error(callback_ref, name, message):
    if callback_ref and not callable(callback_ref):
        _send_event("download_error", {
            "requestId": str(callback_ref),
            "name": name,
            "error": message
        })


def _emit_download_paused(callback_ref, name, filename, progress):
    if callback_ref and not callable(callback_ref):
        _send_event("download_paused", {
            "requestId": str(callback_ref),
            "name": name,
            "filename": filename,
            "progress": progress
        })


def _emit_token(callback_ref, text):
    if not text:
        return
    if "llama_completion:" in text or "saving final output to session file" in text:
        return
    if callable(callback_ref):
        callback_ref(text)
        return
    if callback_ref:
        _send_event("inference_token", {
            "requestId": str(callback_ref),
            "text": text
        })


def _emit_search_status(callback_ref, phase, query="", count=0, sources=None):
    # Transient UI status only (never part of the chat text).
    if callback_ref and not callable(callback_ref):
        payload = {
            "requestId": str(callback_ref),
            "phase": phase
        }
        if query:
            payload["query"] = query
        if count:
            payload["count"] = count
        if sources is not None:
            payload["sources"] = sources
        _send_event("web_search_status", payload)


def _emit_perception_status(callback_ref, phase, image_path=""):
    # Transient UI status only for image analysis
    if callback_ref and not callable(callback_ref):
        payload = {
            "requestId": str(callback_ref),
            "phase": phase,
            "status": "Analyzing image..." if phase == "started" else phase
        }
        if image_path:
            payload["image_path"] = image_path
        _send_event("visual_perception_status", payload)


def _emit_done(callback_ref, ok=True, error_message=""):
    if callable(callback_ref):
        try:
            callback_ref(ok, error_message)
        except TypeError:
            callback_ref()
        return
    if callback_ref:
        _send_event("inference_done", {
            "requestId": str(callback_ref),
            "ok": ok,
            "error": error_message
        })


def _register_process(process):
    with INFERENCE_LOCK:
        ACTIVE_PROCESSES.add(process)


def _unregister_process(process):
    with INFERENCE_LOCK:
        ACTIVE_PROCESSES.discard(process)


def _terminate_process(process):
    if process is None:
        return
    if process.poll() is not None:
        return

    def killer():
        try:
            process.terminate()
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                process.kill()
                process.wait(timeout=5)
            except Exception:
                pass
        except Exception:
            pass

    threading.Thread(target=killer, daemon=True).start()


def list_models():
    models_dir = _ensure_models_dir()
    if not os.path.isdir(models_dir):
        return []

    entries = []
    for filename in os.listdir(models_dir):
        if filename.lower().endswith(".gguf") and not filename.lower().startswith("mmproj"):
            entries.append(filename)
    entries.sort()
    return entries


def get_free_storage():
    models_dir = _ensure_models_dir()
    target_dir = models_dir if os.path.exists(models_dir) else "."
    free_gb = shutil.disk_usage(target_dir).free / float(1024 ** 3)
    return "{0:.1f} GB free".format(free_gb)


def download_model_thread(name, url, progress_callback):
    models_dir = os.path.realpath(_ensure_models_dir())
    clean_name = os.path.basename(name or "")
    url_str = (url or "").strip()
    parsed_url = urllib.parse.urlsplit(url_str)
    if parsed_url.scheme not in ("http", "https") or not parsed_url.netloc:
        _emit_download_error(progress_callback, name, "Invalid download URL")
        return ""

    url_filename = os.path.basename(parsed_url.path)
    filename = url_filename or (clean_name + ".gguf" if clean_name else "model.gguf")
    filename = os.path.basename(filename)
    if not filename or filename in (".", ".."):
        filename = (clean_name + ".gguf") if clean_name and clean_name not in (".", "..") else "model.gguf"

    destination = os.path.realpath(os.path.join(models_dir, filename))
    if not destination.startswith(models_dir + os.sep):
        _emit_download_error(progress_callback, name, "Invalid destination path")
        return ""
    temp_destination = destination + ".part"

    bytes_written = 0
    if os.path.exists(temp_destination):
        bytes_written = os.path.getsize(temp_destination)

    total_size = 0
    try:
        request = urllib.request.Request(url_str, headers={"User-Agent": "UTGPT/0.1"})
        
        try:
            if bytes_written > 0:
                request.add_header("Range", "bytes={0}-".format(bytes_written))
            response = _urlopen(request, timeout=60)
        except urllib.error.HTTPError as http_err:
            if bytes_written > 0:
                bytes_written = 0
                request = urllib.request.Request(url_str, headers={"User-Agent": "UTGPT/0.1"})
                response = _urlopen(request, timeout=60)
            else:
                raise http_err
        except Exception as err:
            if bytes_written > 0:
                bytes_written = 0
                request = urllib.request.Request(url_str, headers={"User-Agent": "UTGPT/0.1"})
                response = _urlopen(request, timeout=60)
            else:
                raise err

        with DOWNLOADS_LOCK:
            if progress_callback in ACTIVE_DOWNLOADS:
                ACTIVE_DOWNLOADS[progress_callback]["response"] = response

        status = response.getcode()
        if status == 206 and bytes_written > 0:
            mode = "ab"
            content_range = response.headers.get("Content-Range", "")
            if "/" in content_range:
                try:
                    total_size = int(content_range.split("/")[-1])
                except ValueError:
                    pass
            if total_size <= 0:
                content_length = int(response.headers.get("Content-Length", "0") or "0")
                total_size = bytes_written + content_length
        else:
            mode = "wb"
            bytes_written = 0
            content_length = int(response.headers.get("Content-Length", "0") or "0")
            total_size = content_length

        _emit_download_progress(progress_callback, name, filename, float(bytes_written) / float(total_size) if total_size > 0 else 0.0)

        with open(temp_destination, mode) as output_file:
            while True:
                with DOWNLOADS_LOCK:
                    task = ACTIVE_DOWNLOADS.get(progress_callback)
                    if not task or task.get("paused") or task.get("canceled"):
                        break

                chunk = response.read(DOWNLOAD_CHUNK_SIZE)
                if not chunk:
                    break
                
                output_file.write(chunk)
                bytes_written += len(chunk)

                if total_size > 0:
                    progress = min(float(bytes_written) / float(total_size), 1.0)
                    _emit_download_progress(progress_callback, name, filename, progress)

        if total_size > 0 and bytes_written < total_size:
            with DOWNLOADS_LOCK:
                task = ACTIVE_DOWNLOADS.get(progress_callback)
            if not (task and (task.get("paused") or task.get("canceled"))):
                raise Exception("Connection closed prematurely ({0}/{1} bytes downloaded)".format(bytes_written, total_size))

        # Check exit cause
        with DOWNLOADS_LOCK:
            task = ACTIVE_DOWNLOADS.get(progress_callback)
            if task and task.get("paused"):
                _emit_download_paused(progress_callback, name, filename, float(bytes_written) / float(total_size) if total_size > 0 else 0.0)
                return
            elif not task or task.get("canceled"):
                if os.path.exists(temp_destination):
                    try:
                        os.remove(temp_destination)
                    except OSError:
                        pass
                _emit_download_error(progress_callback, name, "Download canceled")
                return

        os.replace(temp_destination, destination)
        _emit_download_progress(progress_callback, name, filename, 1.0)
        _emit_download_complete(progress_callback, name, filename)
        return filename
    except Exception as error:
        with DOWNLOADS_LOCK:
            task = ACTIVE_DOWNLOADS.get(progress_callback)
            if task and task.get("paused"):
                _emit_download_paused(progress_callback, name, filename, float(bytes_written) / float(total_size) if total_size > 0 else 0.0)
                return
        _emit_download_error(progress_callback, name, str(error))
        return ""
    finally:
        with DOWNLOADS_LOCK:
            if progress_callback in ACTIVE_DOWNLOADS:
                del ACTIVE_DOWNLOADS[progress_callback]


def download_model(name, url, progress_callback=None):
    with DOWNLOADS_LOCK:
        if progress_callback in ACTIVE_DOWNLOADS:
            task = ACTIVE_DOWNLOADS[progress_callback]
            if task.get("paused"):
                task["paused"] = False
                task["canceled"] = False
                thread = threading.Thread(target=download_model_thread, args=(name, url, progress_callback))
                thread.daemon = True
                thread.start()
                return True
            return False

        task = {
            "name": name,
            "url": url,
            "request_id": progress_callback,
            "paused": False,
            "canceled": False,
            "response": None
        }
        ACTIVE_DOWNLOADS[progress_callback] = task

    thread = threading.Thread(target=download_model_thread, args=(name, url, progress_callback))
    thread.daemon = True
    thread.start()
    return True


def pause_download(request_id):
    with DOWNLOADS_LOCK:
        task = ACTIVE_DOWNLOADS.get(request_id)
        if task:
            task["paused"] = True
            response = task.get("response")
            if response:
                try:
                    response.close()
                except Exception:
                    pass
            return True
    return False


def cancel_download(request_id):
    with DOWNLOADS_LOCK:
        task = ACTIVE_DOWNLOADS.get(request_id)
        if task:
            task["canceled"] = True
            response = task.get("response")
            if response:
                try:
                    response.close()
                except Exception:
                    pass
            return True
    return False


def get_download_states():
    models_dir = _ensure_models_dir()
    states = {}
    
    if os.path.isdir(models_dir):
        for filename in os.listdir(models_dir):
            if filename.lower().endswith(".gguf"):
                states[filename] = {"status": "ready"}
            elif filename.lower().endswith(".gguf.part"):
                base_name = filename[:-5]
                states[base_name] = {"status": "paused", "size": os.path.getsize(os.path.join(models_dir, filename))}

    with DOWNLOADS_LOCK:
        for request_id, task in ACTIVE_DOWNLOADS.items():
            filename = os.path.basename(task["url"].split("?", 1)[0]) or (task["name"] + ".gguf")
            if task.get("paused"):
                states[filename] = {"status": "paused", "requestId": request_id}
            elif task.get("canceled"):
                pass
            else:
                states[filename] = {"status": "downloading", "requestId": request_id}
                
    return states


LLAMA_CLI_READY = False
LLAMA_CLI_ERROR = None
LLAMA_CLI_DOWNLOADING = False

def _download_and_extract_tar(url):
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "UTGPT/0.1"})
        with _urlopen(req, timeout=120) as response:
            tar_data = response.read()
            
        with tarfile.open(fileobj=io.BytesIO(tar_data), mode="r:gz") as tar:
            os.makedirs(MODELS_DIR, exist_ok=True)
            extracted_any = False
            for member in tar.getmembers():
                basename = os.path.basename(member.name)
                dest_path = os.path.join(MODELS_DIR, basename)
                if member.isfile():
                    f = tar.extractfile(member)
                    if f:
                        with open(dest_path, "wb") as dest_file:
                            dest_file.write(f.read())
                        if basename in ["llama-cli", "llama-completion", "llama-server"] or basename.endswith(".so") or ".so." in basename:
                            os.chmod(dest_path, 0o755)
                        extracted_any = True
                elif member.islnk() or member.issym():
                    target_basename = os.path.basename(member.linkname)
                    if os.path.lexists(dest_path):
                        try:
                            os.remove(dest_path)
                        except OSError:
                            pass
                    try:
                        os.symlink(target_basename, dest_path)
                    except OSError:
                        pass
            return extracted_any
    except Exception as e:
        log_error("Failed to download and extract tar from {0}: {1}".format(url, e))
        return False


def ensure_llama_cli():
    cli_path = get_llama_cli_path()
    completion_path = get_llama_completion_path()
    if is_binary_working(cli_path) or is_binary_working(completion_path):
        return True
    
    system = platform.system().lower()
    machine = platform.machine().lower()
    
    arch_map = {
        "aarch64": "arm64",
        "arm64": "arm64",
        "x86_64": "x64",
        "amd64": "x64"
    }
    
    target_arch = arch_map.get(machine)
    if not target_arch:
        target_arch = "arm64" if "arm" in machine or "aarch" in machine else "x64"
        
    urls_to_try = []

    # For arm64 (Ubuntu Touch devices like OnePlus 6T), prioritize our verified base ARMv8-A GLIBC 2.31 compatible build
    if target_arch == "arm64":
        urls_to_try.append("https://github.com/suraj-yadav0/utgpt/releases/download/v0.0.2/llama-compat-bin-ubuntu-arm64.tar.gz")

    # Try resolving latest tag from GitHub API if available
    try:
        import json
        req = urllib.request.Request("https://api.github.com/repos/ggml-org/llama.cpp/releases?per_page=5", headers={"User-Agent": "UTGPT/0.1"})
        with _urlopen(req, timeout=10) as response:
            releases = json.loads(response.read().decode())
            expected_asset_suffix = f"-bin-ubuntu-{target_arch}.tar.gz"
            for release in releases:
                r_tag = release.get("tag_name")
                if not r_tag:
                    continue
                assets = release.get("assets", [])
                expected_asset_name = f"llama-{r_tag}{expected_asset_suffix}"
                if any(asset.get("name") == expected_asset_name for asset in assets):
                    api_url = f"https://github.com/ggml-org/llama.cpp/releases/download/{r_tag}/llama-{r_tag}-bin-ubuntu-{target_arch}.tar.gz"
                    if api_url not in urls_to_try:
                        urls_to_try.append(api_url)
                    break
    except Exception as e:
        log_error("Error fetching latest release from GitHub API: {0}".format(e))
        
    if not urls_to_try:
        fallback_url = f"https://github.com/suraj-yadav0/utgpt/releases/download/v0.0.2/llama-compat-bin-ubuntu-{target_arch}.tar.gz"
        urls_to_try.append(fallback_url)

    for url in urls_to_try:
        log_info("Attempting to download llama-cli binary from: {0}".format(url))
        if _download_and_extract_tar(url):
            cli_path = get_llama_cli_path()
            completion_path = get_llama_completion_path()
            if is_binary_working(cli_path) or is_binary_working(completion_path):
                log_info("Successfully downloaded and verified working llama-cli binary.")
                return True
            else:
                log_error("Downloaded binary from {0} failed verification.".format(url))

    return False


def download_llama_cli_in_background():
    global LLAMA_CLI_READY, LLAMA_CLI_ERROR, LLAMA_CLI_DOWNLOADING
    LLAMA_CLI_DOWNLOADING = True
    LLAMA_CLI_ERROR = None
    _send_event("inference_engine_status", {"status": "downloading", "error": ""})
    try:
        if ensure_llama_cli():
            cli_path = get_llama_cli_path()
            completion_path = get_llama_completion_path()
            if is_binary_working(cli_path) or is_binary_working(completion_path):
                LLAMA_CLI_READY = True
            else:
                LLAMA_CLI_READY = False
                LLAMA_CLI_ERROR = "Downloaded binary is incompatible with this device (Illegal instruction / crash)."
        else:
            if not LLAMA_CLI_ERROR:
                LLAMA_CLI_ERROR = "Failed to download llama-cli from GitHub"
    except Exception as e:
        LLAMA_CLI_ERROR = str(e)
    finally:
        LLAMA_CLI_DOWNLOADING = False
        _send_event("inference_engine_status", {
            "status": "ready" if LLAMA_CLI_READY else "error",
            "error": LLAMA_CLI_ERROR or ""
        })

def start_inference_engine_download():
    global LLAMA_CLI_READY, LLAMA_CLI_DOWNLOADING
    if LLAMA_CLI_DOWNLOADING:
        return False
    if LLAMA_CLI_READY:
        return True
    thread = threading.Thread(target=download_llama_cli_in_background)
    thread.daemon = True
    thread.start()
    return True

def get_inference_engine_status():
    global LLAMA_CLI_READY, LLAMA_CLI_ERROR, LLAMA_CLI_DOWNLOADING
    cli_path = get_llama_cli_path()
    completion_path = get_llama_completion_path()
    
    if is_binary_working(cli_path) and is_binary_working(completion_path):
        LLAMA_CLI_READY = True
        status = "ready"
        err_msg = ""
    elif LLAMA_CLI_DOWNLOADING:
        status = "downloading"
        err_msg = ""
    else:
        status = "error" if LLAMA_CLI_ERROR else "not_started"
        err_msg = str(LLAMA_CLI_ERROR) if LLAMA_CLI_ERROR else ""
        
    return {
        "status": status,
        "error": err_msg
    }

def delete_model(filename):
    if not filename:
        return False
    _clear_model_prompt_cache(filename)
    models_dir = os.path.realpath(_ensure_models_dir())
    clean_name = os.path.basename(filename)
    if not clean_name or clean_name in (".", ".."):
        return False
    filepath = os.path.realpath(os.path.join(models_dir, clean_name))
    if not filepath.startswith(models_dir + os.sep):
        return False
    if os.path.exists(filepath):
        try:
            os.remove(filepath)
            return True
        except OSError:
            return False
    return False

def clear_partial_download(filename):
    if not filename:
        return False
    models_dir = os.path.realpath(_ensure_models_dir())
    clean_name = os.path.basename(filename)
    if not clean_name or clean_name in (".", ".."):
        return False
    part_filepath = os.path.realpath(os.path.join(models_dir, clean_name + ".part"))
    if not part_filepath.startswith(models_dir + os.sep):
        return False
    if os.path.exists(part_filepath):
        try:
            os.remove(part_filepath)
            return True
        except OSError:
            return False
    return False


DB_PATH = os.path.expanduser("~/.local/share/utgpt.surajyadav/chat_history.db")
DB_INITIALIZED = False
DB_INIT_LOCK = threading.Lock()

@contextmanager
def _get_db_context():
    if not DB_INITIALIZED:
        init_db()
    conn = sqlite3.connect(DB_PATH, timeout=10.0)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=10000")
    try:
        with conn:
            yield conn
    finally:
        conn.close()

def init_db():
    global DB_INITIALIZED
    with DB_INIT_LOCK:
        if DB_INITIALIZED:
            return
        os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
        conn = sqlite3.connect(DB_PATH, timeout=10.0)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=10000")
        try:
            with conn:
                cursor = conn.cursor()
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS sessions (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        title TEXT NOT NULL,
                        created_at REAL NOT NULL
                    )
                """)
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS messages (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        role TEXT NOT NULL,
                        text TEXT NOT NULL,
                        timestamp REAL NOT NULL,
                        sources TEXT DEFAULT '',
                        image_path TEXT DEFAULT ''
                    )
                """)

                cursor.execute("PRAGMA table_info(messages)")
                columns = [row[1] for row in cursor.fetchall()]
                if 'session_id' not in columns:
                    try:
                        cursor.execute("ALTER TABLE messages ADD COLUMN session_id INTEGER")
                    except sqlite3.OperationalError:
                        pass
                if 'sources' not in columns:
                    try:
                        cursor.execute("ALTER TABLE messages ADD COLUMN sources TEXT DEFAULT ''")
                    except sqlite3.OperationalError:
                        pass
                if 'image_path' not in columns:
                    try:
                        cursor.execute("ALTER TABLE messages ADD COLUMN image_path TEXT DEFAULT ''")
                    except sqlite3.OperationalError:
                        pass

                cursor.execute("SELECT COUNT(*) FROM messages WHERE session_id IS NULL")
                null_count = cursor.fetchone()[0]
                if null_count > 0:
                    cursor.execute("INSERT INTO sessions (title, created_at) VALUES (?, ?)", ("Previous Chat", time.time()))
                    default_session_id = cursor.lastrowid
                    cursor.execute("UPDATE messages SET session_id = ? WHERE session_id IS NULL", (default_session_id,))

                cursor.execute("DELETE FROM messages WHERE text LIKE '%Loading model%' OR text LIKE '%<start_of_turn>%' OR text LIKE '%<|im_start|>%' OR text LIKE '%<|start_header_id|>%'")
            DB_INITIALIZED = True
        finally:
            conn.close()

def get_sessions():
    with _get_db_context() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT id, title, created_at FROM sessions ORDER BY created_at DESC")
        rows = cursor.fetchall()
        return [{"id": r[0], "title": r[1], "created_at": r[2]} for r in rows]

def get_latest_session_id():
    with _get_db_context() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT id FROM sessions ORDER BY created_at DESC LIMIT 1")
        row = cursor.fetchone()
        return row[0] if row else None

def delete_session(session_id):
    if not session_id:
        return False
    _clear_session_prompt_cache(session_id)
    with _get_db_context() as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM messages WHERE session_id = ?", (session_id,))
        cursor.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
        return True

def load_chat_history(session_id=None):
    with _get_db_context() as conn:
        cursor = conn.cursor()
        if not session_id:
            cursor.execute("SELECT id FROM sessions ORDER BY created_at DESC LIMIT 1")
            row = cursor.fetchone()
            if not row:
                return []
            session_id = row[0]

        cursor.execute("SELECT role, text, sources, image_path FROM messages WHERE session_id = ? ORDER BY id ASC", (session_id,))
        rows = cursor.fetchall()
        return [{"role": r, "text": t, "sources": s or "", "image_path": img or ""} for r, t, s, img in rows]

def add_chat_message(role, text, session_id=None, sources="", image_path=""):
    with _get_db_context() as conn:
        cursor = conn.cursor()
        if not session_id:
            title = text.strip()
            title = " ".join(title.split())
            if len(title) > 30:
                title = title[:27] + "..."
            if not title:
                title = "New Chat"

            cursor.execute("INSERT INTO sessions (title, created_at) VALUES (?, ?)", (title, time.time()))
            session_id = cursor.lastrowid

        cursor.execute("INSERT INTO messages (session_id, role, text, timestamp, sources, image_path) VALUES (?, ?, ?, ?, ?, ?)", 
                       (session_id, role, text, time.time(), sources or "", image_path or ""))
        return session_id

def clear_chat_history():
    _clear_all_prompt_cache()
    with _get_db_context() as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM messages")
        cursor.execute("DELETE FROM sessions")
        return True

def truncate_session_messages(session_id, keep_count):
    if not session_id:
        return False
    _clear_session_prompt_cache(session_id)
    keep_count = max(0, int(keep_count))
    with _get_db_context() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            DELETE FROM messages
            WHERE session_id = ?
              AND id NOT IN (
                  SELECT id FROM messages
                  WHERE session_id = ?
                  ORDER BY id ASC
                  LIMIT ?
              )
        """, (session_id, session_id, keep_count))
        return True

def get_model_metadata(model_filename):
    # Try local models.json first
    try:
        if os.path.exists(MODELS_JSON_PATH):
            with open(MODELS_JSON_PATH, "r", encoding="utf-8") as f:
                catalog = json.load(f)
                for item in catalog:
                    if item.get("filename") == model_filename:
                        return item
    except Exception:
        pass

    # Fallback to DEFAULT_CATALOG
    for item in DEFAULT_CATALOG:
        if item.get("filename") == model_filename:
            return item

    return None

def normalize_image_path(image_path):
    if not image_path:
        return ""
    clean = str(image_path).strip()
    if clean.startswith("file://"):
        clean = urllib.parse.unquote(clean[7:])
        if clean.startswith("localhost/"):
            clean = clean[9:]
    elif clean.startswith("file:/"):
        clean = urllib.parse.unquote(clean[5:])
    elif clean.startswith("file:"):
        clean = urllib.parse.unquote(clean[5:])
    elif "%" in clean:
        clean = urllib.parse.unquote(clean)
    if not clean.startswith("/") and os.path.exists("/" + clean):
        clean = "/" + clean
    return clean


def _ensure_attachments_dir():
    candidates = [
        os.path.expanduser("~/.local/share/utgpt.surajyadav/attachments"),
        "/tmp/utgpt_attachments",
        "/tmp"
    ]
    for d in candidates:
        try:
            os.makedirs(d, exist_ok=True)
            if os.path.exists(d) and os.access(d, os.W_OK):
                return d
        except OSError:
            continue
    return "/tmp"


def stage_image_attachment(file_path):
    clean_path = normalize_image_path(file_path)
    if not clean_path or not os.path.exists(clean_path):
        log_error("stage_image_attachment: file not found: {0}".format(clean_path))
        return ""

    attachments_dir = _ensure_attachments_dir()
    filename = os.path.basename(clean_path)
    timestamp = int(time.time() * 1000)
    dest_path = os.path.join(attachments_dir, f"{timestamp}_{filename}")
    try:
        shutil.copy2(clean_path, dest_path)
        log_info("stage_image_attachment: staged image to {0}".format(dest_path))
        return dest_path
    except Exception as e:
        log_error("stage_image_attachment copy error: {0}".format(e))
        return clean_path


def open_desktop_image_picker():
    try:
        res = subprocess.run(
            ["zenity", "--file-selection", "--title=Select Image", "--file-filter=Image files | *.png *.jpg *.jpeg *.webp *.bmp", "--file-filter=All files | *"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=120
        )
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip()
    except Exception as e:
        log_error("open_desktop_image_picker error: {0}".format(e))
    return ""


def get_prompt_and_boundary(model_filename, current_query, recent_history, context_msgs, image_path="", vision_enabled=True):
    """
    Formats the conversation prompt using model-specific templates,
    integrating real-time context (such as web search) in the system prompt.
    Includes context window budgeting to prevent leakage and out-of-token crashes.
    """
    effective_query = current_query
    clean_image = normalize_image_path(image_path)
    vision_active = False

    if vision_enabled and clean_image and os.path.exists(clean_image):
        obs = get_image_perception(clean_image, vision_enabled=vision_enabled)
        if obs:
            vision_active = True
            prompt_query = current_query.strip() if current_query else ""
            if not prompt_query:
                prompt_query = "Describe this image in detail based on the visual observation."
            effective_query = f"{obs}\n\n{prompt_query}"

    # Check recent history for image attachments if vision is enabled
    processed_history = []
    for msg in recent_history:
        m_copy = dict(msg)
        hist_img = normalize_image_path(m_copy.get("image_path", ""))
        if vision_enabled and hist_img and os.path.exists(hist_img):
            vision_active = True
            hist_obs = get_image_perception(hist_img, vision_enabled=vision_enabled)
            if hist_obs and "[Visual Observation]" not in m_copy.get("content", ""):
                orig_c = m_copy.get("content", "")
                m_copy["content"] = f"{hist_obs}\n\n{orig_c}" if orig_c else hist_obs
        processed_history.append(m_copy)

    model_lower = model_filename.lower()
    metadata = get_model_metadata(model_filename)
    
    max_context = 2048
    template_type = None
    if metadata:
        max_context = metadata.get("maxContext", 2048)
        template_type = metadata.get("promptTemplate")

    if not template_type:
        if "base" in model_lower:
            template_type = "default"
        elif "llama-3" in model_lower or "granite" in model_lower:
            template_type = "llama3"
        elif "qwen" in model_lower or "deepseek" in model_lower or "smollm" in model_lower:
            template_type = "chatml"
        elif "gemma" in model_lower:
            template_type = "gemma"
        elif "phi-3" in model_lower:
            template_type = "phi3"
        elif "tinyllama" in model_lower:
            template_type = "zephyr"
        else:
            template_type = "default"

    # Context budgeting: reserve 25% of context window for generation
    safe_token_budget = int(max_context * 0.75)
    query_tokens = len(effective_query) // 4
    
    allowed_recent_history = []
    allowed_context_msgs = []
    current_tokens = query_tokens + 50  # buffer for system prompt structure

    # 1. Budget recent chat history first (newest to oldest)
    for msg in reversed(processed_history):
        content = msg.get("content", "")
        msg_tok = len(content) // 4
        if current_tokens + msg_tok < safe_token_budget:
            allowed_recent_history.insert(0, msg)
            current_tokens += msg_tok

    # 2. Budget RAG context next
    for msg in context_msgs:
        text = msg.get("text", "")
        msg_tok = len(text) // 4
        if current_tokens + msg_tok < safe_token_budget:
            allowed_context_msgs.append(msg)
            current_tokens += msg_tok

    context_str = ""
    user_context_str = ""
    if allowed_context_msgs:
        for msg in allowed_context_msgs:
            text_cleaned = msg.get("text", "").strip()
            if text_cleaned:
                if msg.get("role") == "user":
                    user_context_str += f"{text_cleaned}\n\n"
                else:
                    context_str += f"{text_cleaned}\n\n"
    if user_context_str:
        effective_query = f"{user_context_str}{effective_query}"

    base_system = "You are a helpful assistant."
    if vision_active:
        vision_instruction = (
            "You have on-device visual perception enabled via Cactus Mirage. "
            "When an image is attached, a [Visual Observation] block provides accurate ground-truth visual data "
            "(Primary Subject, scene description, detected objects with spatial positions, OCR text, and visual analysis). "
            "Use this visual observation as direct ground truth to answer questions about the image naturally, "
            "accurately, and in detail. Focus on the Primary Subject and Detected Objects. "
            "Never hallucinate unseen objects, and never claim or refuse that you cannot see images."
        )
        system_content = f"{base_system}\n\n{vision_instruction}"
    else:
        system_content = base_system

    if context_str:
        system_content += f"\n\n{context_str}"

    # Format using resolved template_type
    prompt = ""
    boundary = ""
    if template_type == "llama3":
        prompt = f"<|begin_of_text|><|start_header_id|>system<|end_header_id|>\n\n{system_content}<|eot_id|>"
        for msg in allowed_recent_history:
            role = msg.get("role", "user")
            content = msg.get("content", "")
            prompt += f"<|start_header_id|>{role}<|end_header_id|>\n\n{content}<|eot_id|>"
        prompt += f"<|start_header_id|>user<|end_header_id|>\n\n{effective_query}<|eot_id|>"
        prompt += "<|start_header_id|>assistant<|end_header_id|>\n\n"
        boundary = "<|start_header_id|>assistant<|end_header_id|>\n\n"

    elif template_type == "chatml":
        prompt = f"<|im_start|>system\n{system_content}<|im_end|>\n"
        for msg in allowed_recent_history:
            role = msg.get("role", "user")
            content = msg.get("content", "")
            prompt += f"<|im_start|>{role}\n{content}<|im_end|>\n"
        prompt += f"<|im_start|>user\n{effective_query}<|im_end|>\n"
        prompt += "<|im_start|>assistant\n"
        boundary = "<|im_start|>assistant\n"

    elif template_type == "zephyr":
        prompt = f"<|system|>\n{system_content}</s>\n"
        for msg in allowed_recent_history:
            role = msg.get("role", "user")
            content = msg.get("content", "")
            prompt += f"<|{role}|>\n{content}</s>\n"
        prompt += f"<|user|>\n{effective_query}</s>\n"
        prompt += "<|assistant|>\n"
        boundary = "<|assistant|>\n"

    elif template_type == "gemma":
        prompt = "<bos>"
        prompt += f"<start_of_turn>system\n{system_content}<end_of_turn>\n"
        for msg in allowed_recent_history:
            role = msg.get("role", "user")
            content = msg.get("content", "")
            prompt += f"<start_of_turn>{role}\n{content}<end_of_turn>\n"
        prompt += f"<start_of_turn>user\n{effective_query}<end_of_turn>\n"
        prompt += "<start_of_turn>assistant\n"
        boundary = "<start_of_turn>assistant\n"

    elif template_type == "phi3":
        prompt = "<s>"
        prompt += f"<|system|>\n{system_content}<|end|>\n"
        for msg in allowed_recent_history:
            role = msg.get("role", "user")
            content = msg.get("content", "")
            prompt += f"<|{role}|>\n{content}<|end|>\n"
        prompt += f"<|user|>\n{effective_query}<|end|>\n"
        prompt += "<|assistant|>\n"
        boundary = "<|assistant|>\n"

    else:
        prompt = ""
        if system_content:
            prompt += f"System: {system_content}\n"
        for msg in allowed_recent_history:
            role = msg.get("role", "user").capitalize()
            content = msg.get("content", "")
            prompt += f"{role}: {content}\n"
        prompt += f"User: {effective_query}\nAssistant:"
        boundary = "Assistant:"

    if "deepseek-r1" in model_lower:
        prompt += "<think>\n"

    return prompt, boundary

def _bound_recent_history(recent_history, max_messages=MAX_HISTORY_MESSAGES, max_chars=MAX_HISTORY_CHARS):
    if not recent_history or not isinstance(recent_history, list):
        return []
    recent = recent_history[-max_messages:]
    picked = []
    total_chars = 0
    for msg in reversed(recent):
        content = msg.get("content", "") if isinstance(msg, dict) else str(msg)
        msg_len = len(content)
        if picked and total_chars + msg_len > max_chars:
            break
        total_chars += msg_len
        picked.insert(0, msg)
    return picked


_SERVER_LOCK = threading.Lock()
_SERVER_STATE = {
    "process": None,
    "port": None,
    "model_path": None,
    "threads": None,
    "ctx_size": None,
    "flash_attn": None,
    "kv_cache": None,
    "idle_timer": None,
    "auto_unload_minutes": 10,
}


def _find_free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _clear_idle_timer_locked():
    timer = _SERVER_STATE.get("idle_timer")
    if timer is not None:
        try:
            timer.cancel()
        except Exception:
            pass
        _SERVER_STATE["idle_timer"] = None


def _arm_idle_timer(auto_unload_minutes):
    try:
        minutes = int(auto_unload_minutes)
    except (ValueError, TypeError):
        minutes = 10
    with _SERVER_LOCK:
        _clear_idle_timer_locked()
        _SERVER_STATE["auto_unload_minutes"] = minutes
        if minutes <= 0 or _SERVER_STATE.get("process") is None:
            return
        timer = threading.Timer(minutes * 60.0, unload_model)
        timer.daemon = True
        timer.start()
        _SERVER_STATE["idle_timer"] = timer


def unload_model():
    with _SERVER_LOCK:
        _clear_idle_timer_locked()
        proc = _SERVER_STATE.get("process")
        _SERVER_STATE["process"] = None
        _SERVER_STATE["port"] = None
        _SERVER_STATE["model_path"] = None
        _SERVER_STATE["threads"] = None
        _SERVER_STATE["ctx_size"] = None
        _SERVER_STATE["flash_attn"] = None
        _SERVER_STATE["kv_cache"] = None
    if proc is not None:
        _terminate_process(proc)
        log_info("Unloaded persistent llama-server from memory")
    _send_event("model_status", {"loaded": False, "model": ""})
    return True


def get_loaded_model_status():
    server_path = get_llama_server_path()
    with _SERVER_LOCK:
        proc = _SERVER_STATE.get("process")
        alive = proc is not None and proc.poll() is None
        model_path = _SERVER_STATE.get("model_path") if alive else None
    return {
        "loaded": bool(alive and model_path),
        "model": os.path.basename(model_path) if model_path else "",
        "engine": "server" if alive else "subprocess",
        "server_available": os.path.exists(server_path),
    }


def _ensure_llama_server(model_path, threads, ctx_size, flash_attn, kv_cache, cancel_token=None):
    server_path = get_llama_server_path()
    if not os.path.exists(server_path):
        return None
    if not os.access(server_path, os.X_OK):
        try:
            os.chmod(server_path, 0o755)
        except OSError as chmod_err:
            log_error("Cannot mark llama-server executable: {0}".format(chmod_err))
            return None
    if not os.access(server_path, os.X_OK):
        return None

    with _SERVER_LOCK:
        _clear_idle_timer_locked()
        proc = _SERVER_STATE.get("process")
        if (
            proc is not None
            and proc.poll() is None
            and _SERVER_STATE.get("model_path") == model_path
            and _SERVER_STATE.get("threads") == threads
            and _SERVER_STATE.get("ctx_size") == ctx_size
            and _SERVER_STATE.get("flash_attn") == flash_attn
            and _SERVER_STATE.get("kv_cache") == kv_cache
        ):
            return _SERVER_STATE["port"]

    if proc is not None:
        unload_model()

    port = _find_free_port()
    batch_size = min(512, max(32, ctx_size))
    ubatch_size = min(256, batch_size)
    cmd = [
        server_path,
        "-m", model_path,
        "--host", "127.0.0.1",
        "--port", str(port),
        "-t", str(int(threads)),
        "-tb", str(int(threads)),
        "-c", str(int(ctx_size)),
        "-b", str(batch_size),
        "-ub", str(ubatch_size),
        "-fa", str(flash_attn),
        "--no-webui",
    ]
    if kv_cache in ("q8_0", "q4_0"):
        cmd.extend(["-ctk", kv_cache, "-ctv", kv_cache])

    env = _build_llama_env()
    preexec = _preexec_set_pdeathsig if sys.platform.startswith("linux") else None
    log_info("Starting persistent llama-server on port {0} for {1}".format(port, os.path.basename(model_path)))
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            env=env,
            preexec_fn=preexec,
        )
    except Exception as popen_err:
        log_error("Failed to start llama-server ({0}), falling back to subprocess".format(popen_err))
        return None

    health_url = "http://127.0.0.1:{0}/health".format(port)
    deadline = time.time() + 45.0
    ready = False
    while time.time() < deadline:
        if cancel_token is not None and cancel_token.is_set():
            _terminate_process(proc)
            return None
        if proc.poll() is not None:
            err = b""
            try:
                err = proc.stderr.read() if proc.stderr else b""
            except Exception:
                pass
            log_error("llama-server exited early ({0}): {1}".format(proc.returncode, err.decode("utf-8", errors="replace")))
            return None
        try:
            with urllib.request.urlopen(health_url, timeout=1.0) as resp:
                if resp.status == 200:
                    ready = True
                    break
        except Exception:
            time.sleep(0.15)

    if not ready:
        _terminate_process(proc)
        log_error("Timed out waiting for llama-server /health on port {0}".format(port))
        return None

    with _SERVER_LOCK:
        _SERVER_STATE["process"] = proc
        _SERVER_STATE["port"] = port
        _SERVER_STATE["model_path"] = model_path
        _SERVER_STATE["threads"] = threads
        _SERVER_STATE["ctx_size"] = ctx_size
        _SERVER_STATE["flash_attn"] = flash_attn
        _SERVER_STATE["kv_cache"] = kv_cache

    _send_event("model_status", {"loaded": True, "model": os.path.basename(model_path)})
    return port


def _run_server_completion(port, model_filename, prompt, temperature, max_tokens, stop_tokens, token_callback, done_callback, cancel_token):
    url = "http://127.0.0.1:{0}/completion".format(port)
    payload = json.dumps({
        "prompt": prompt,
        "n_predict": int(max_tokens),
        "temperature": float(temperature),
        "stop": stop_tokens,
        "stream": True,
        "cache_prompt": True,
    }).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={"Content-Type": "application/json", "Accept": "text/event-stream"},
        method="POST",
    )

    has_emitted_content = False
    if "deepseek-r1" in model_filename.lower():
        _emit_token(token_callback, "<think>\n")
        has_emitted_content = True

    with urllib.request.urlopen(req, timeout=300) as resp:
        for raw_line in resp:
            if cancel_token.is_set():
                break
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line or not line.startswith("data:"):
                continue
            data_str = line[5:].strip()
            if data_str == "[DONE]":
                break
            try:
                chunk = json.loads(data_str)
            except ValueError:
                continue
            text = chunk.get("content", "")
            if text:
                if not has_emitted_content:
                    text = text.lstrip()
                    if not text:
                        continue
                    has_emitted_content = True
                for marker in ("<|im_end|>", "</im_end>", "<|eot_id|>", "<end_of_turn>", "<|end|>", "</s>"):
                    text = text.replace(marker, "")
                if text:
                    _emit_token(token_callback, text)
            if chunk.get("stop"):
                break

    if not cancel_token.is_set():
        _emit_done(done_callback, ok=True, error_message="")
    return True


def run_inference(model_filename, user_message, temperature, max_tokens, *args, **kwargs):
    defaults = [4, 2048, "auto", "f16", False, None, None, "", "", True, False, 10]
    image_path = kwargs.get("image_path", "")
    vision_enabled = kwargs.get("vision_enabled", True)
    battery_saver = bool(kwargs.get("battery_saver", False))
    auto_unload_minutes = kwargs.get("auto_unload_minutes", 10)

    if len(args) == 2 and (callable(args[0]) or (isinstance(args[0], str) and not str(args[0]).isdigit())):
        threads, ctx_size, flash_attn, kv_cache, web_search_enabled = defaults[:5]
        token_callback, done_callback = args
        session_id = defaults[7]
        img_arg = defaults[8]
        vis_enabled_arg = defaults[9]
    elif len(args) == 3 and (callable(args[0]) or (isinstance(args[0], str) and not str(args[0]).isdigit())):
        threads, ctx_size, flash_attn, kv_cache, web_search_enabled = defaults[:5]
        token_callback, done_callback, session_id = args
        img_arg = defaults[8]
        vis_enabled_arg = defaults[9]
    elif len(args) == 4 and (callable(args[0]) or (isinstance(args[0], str) and not str(args[0]).isdigit())):
        threads, ctx_size, flash_attn, kv_cache, web_search_enabled = defaults[:5]
        token_callback, done_callback, session_id, img_arg = args
        vis_enabled_arg = defaults[9]
    elif len(args) == 5 and (callable(args[0]) or (isinstance(args[0], str) and not str(args[0]).isdigit())):
        threads, ctx_size, flash_attn, kv_cache, web_search_enabled = defaults[:5]
        token_callback, done_callback, session_id, img_arg, vis_enabled_arg = args
    else:
        values = list(args) + defaults[len(args):]
        threads, ctx_size, flash_attn, kv_cache, web_search_enabled, token_callback, done_callback, session_id, img_arg, vis_enabled_arg, saver_arg, unload_arg = values[:12]
        if "battery_saver" not in kwargs:
            battery_saver = bool(saver_arg)
        if "auto_unload_minutes" not in kwargs:
            auto_unload_minutes = unload_arg

    if not image_path and img_arg:
        image_path = str(img_arg).strip()
    if vis_enabled_arg is not None:
        vision_enabled = bool(vis_enabled_arg)

    try:
        threads = int(threads)
    except (ValueError, TypeError):
        threads = 4
    try:
        ctx_size = int(ctx_size)
    except (ValueError, TypeError):
        ctx_size = 2048
    if battery_saver:
        threads = min(threads, SAVER_THREADS)
        ctx_size = min(ctx_size, SAVER_MAX_CTX)
        try:
            max_tokens = min(int(max_tokens), SAVER_MAX_TOKENS)
        except (ValueError, TypeError):
            max_tokens = SAVER_MAX_TOKENS
    session_id = str(session_id or "").strip()
    if session_id in ("null", "undefined"):
        session_id = ""
    flash_attn = str(flash_attn or "auto")
    kv_cache = str(kv_cache or "f16")
    web_search_val = web_search_enabled
    web_search_str = str(web_search_val).lower().strip()
    web_search_mode = "on" if web_search_str in ("true", "1", "on") else "off"

    log_info("Entering run_inference with model={0}, threads={1}, ctx_size={2}, flash_attn={3}, web_search={4}, session_id={5}".format(
        model_filename, threads, ctx_size, flash_attn, web_search_val, session_id or "none"))
    
    if isinstance(user_message, dict):
        if not image_path:
            image_path = user_message.get("image_path") or user_message.get("image") or ""
        current_query = user_message.get("content") or user_message.get("query") or user_message.get("text") or ""
        recent_history = []
    elif isinstance(user_message, tuple) and len(user_message) >= 2:
        current_query = str(user_message[0])
        if not image_path:
            image_path = str(user_message[1])
        recent_history = []
    elif isinstance(user_message, list) and len(user_message) > 0:
        last_item = user_message[-1]
        if isinstance(last_item, dict):
            current_query = last_item.get("content", "")
            if not image_path:
                image_path = last_item.get("image_path") or last_item.get("image") or ""
        else:
            current_query = str(last_item)
        recent_history = user_message[-21:-1] if len(user_message) > 1 else []
    else:
        current_query = str(user_message)
        recent_history = []

    hist_limit = SAVER_HISTORY_MESSAGES if battery_saver else MAX_HISTORY_MESSAGES
    char_limit = SAVER_HISTORY_CHARS if battery_saver else MAX_HISTORY_CHARS
    recent_history = _bound_recent_history(recent_history, max_messages=hist_limit, max_chars=char_limit)

    image_path = str(image_path or "").strip()
    if image_path in ("null", "undefined"):
        image_path = ""

    model_path = os.path.join(_ensure_models_dir(), model_filename)

    if not model_filename:
        log_error("No model selected")
        _emit_done(done_callback, ok=False, error_message="No model selected.")
        return False

    if not os.path.exists(model_path):
        log_error("Model file not found at {0}".format(model_path))
        _emit_done(done_callback, ok=False, error_message="Model file not found: {0}".format(model_filename))
        return False

    cli_path = get_llama_completion_path() if os.path.exists(get_llama_completion_path()) else get_llama_cli_path()
    server_path = get_llama_server_path()
    if not os.path.exists(cli_path) and not os.path.exists(server_path):
        global LLAMA_CLI_ERROR, LLAMA_CLI_DOWNLOADING
        if LLAMA_CLI_ERROR:
            error_msg = "Missing inference engine. Downloader error: " + str(LLAMA_CLI_ERROR)
        elif LLAMA_CLI_DOWNLOADING:
            error_msg = "Inference engine is still downloading. Please try again in a moment."
        else:
            error_msg = "Inference engine has not been downloaded yet. Please go to Settings to download it."
        log_error("inference engine not found: {0}".format(error_msg))
        _emit_done(done_callback, ok=False, error_message=error_msg)
        return False

    cancel_token = threading.Event()
    with INFERENCE_LOCK:
        ACTIVE_TOKENS.add(cancel_token)

    def worker():
        process = None
        try:
            if cancel_token.is_set():
                _emit_done(done_callback, ok=False, error_message="Inference canceled")
                return

            web_context_msgs = []
            should_search = (web_search_mode == "on")

            if should_search:
                search_query = clean_search_query(current_query)
                is_local_tool = (
                    evaluate_math_expression(current_query) is not None
                    or evaluate_datetime_query(current_query) is not None
                )
                log_info("Performing web search (mode={0}) for query: {1} (raw: {2})".format(web_search_mode, search_query, current_query))
                if not is_local_tool:
                    _emit_search_status(token_callback, "started", query=search_query)
                try:
                    search_results = search_web(search_query, num_results=3)
                    if search_results:
                        sources = [{"title": res.get("title", ""), "url": res.get("url", "")} for res in search_results]
                        if not is_local_tool:
                            _emit_search_status(token_callback, "found", query=search_query, count=len(sources), sources=sources)
                        if token_callback and not callable(token_callback):
                            _send_event("web_search_sources", {
                                "requestId": str(token_callback),
                                "sources": sources
                            })
                        formatted_web = (
                            "Real-time Web Search Results:\n"
                            "Answer the user query directly and accurately using the data provided in these search results. "
                            "State the actual facts, figures, conditions, or answers directly rather than referring the user to visit websites or search engines. "
                            "If the user is asking for weather or location-specific data without specifying a city, ask which city they want the forecast for.\n\n"
                        )
                        for idx, res in enumerate(search_results, 1):
                            title = res.get('title', '')
                            snippet = res.get('snippet', '')
                            url = res.get('url', '')
                            formatted_web += f"[{idx}] Title: {title}\n    Snippet: {snippet}\n    Source: {url}\n\n"
                        web_context_msgs = [{"role": "user", "text": formatted_web}]
                    else:
                        log_info("Web search returned no results, relying on model knowledge.")
                finally:
                    if not is_local_tool:
                        _emit_search_status(token_callback, "finished")

            if cancel_token.is_set():
                _emit_done(done_callback, ok=False, error_message="Inference canceled")
                return

            clean_img = normalize_image_path(image_path)
            if clean_img and os.path.exists(clean_img) and mirage_vision and vision_enabled:
                log_info("Analyzing image at: {0}".format(clean_img))
                _emit_perception_status(token_callback, "started", image_path=clean_img)
                try:
                    obs = mirage_vision.get_image_perception(clean_img, vision_enabled=True)
                    log_info("Mirage perception generated for {0} (length={1})".format(clean_img, len(obs) if obs else 0))
                    log_debug("Visual Observation:\n{0}".format(obs))
                except Exception as img_err:
                    log_error("Image perception error: {0}".format(img_err))
                finally:
                    _emit_perception_status(token_callback, "finished", image_path=clean_img)

            if cancel_token.is_set():
                _emit_done(done_callback, ok=False, error_message="Inference canceled")
                return

            context_msgs = web_context_msgs
            prompt, boundary = get_prompt_and_boundary(
                model_filename, current_query, recent_history, context_msgs, image_path=clean_img, vision_enabled=vision_enabled
            )
            log_debug("Constructed prompt: {0}".format(repr(prompt)))

            is_completion = "llama-completion" in cli_path
            log_info("Launching inference engine: {0}".format(cli_path))

            # Determine template type to pass correct reverse prompts/stop tokens
            metadata = get_model_metadata(model_filename)
            template_type = None
            if metadata:
                template_type = metadata.get("promptTemplate")
            if not template_type:
                model_lower = model_filename.lower()
                if "base" in model_lower:
                    template_type = "default"
                elif "llama-3" in model_lower or "granite" in model_lower:
                    template_type = "llama3"
                elif "qwen" in model_lower or "deepseek" in model_lower or "smollm" in model_lower:
                    template_type = "chatml"
                elif "gemma" in model_lower:
                    template_type = "gemma"
                elif "phi-3" in model_lower:
                    template_type = "phi3"
                elif "tinyllama" in model_lower:
                    template_type = "zephyr"

            stop_tokens = []
            if template_type == "llama3":
                stop_tokens = ["<|eot_id|>", "<|start_header_id|>"]
            elif template_type == "chatml":
                stop_tokens = ["<|im_end|>", "<|im_start|>", "</im_end>"]
            elif template_type == "zephyr":
                stop_tokens = ["</s>", "<|user|>"]
            elif template_type == "gemma":
                stop_tokens = ["<end_of_turn>", "<start_of_turn>"]
            elif template_type == "phi3":
                stop_tokens = ["<|end|>", "<|user|>"]
            elif template_type == "default":
                stop_tokens = ["\nUser:", "\nAssistant:", "\nSystem:"]

            batch_size = min(512, max(32, ctx_size))
            ubatch_size = min(256, batch_size)
            additional_args = [
                "-t", str(int(threads)),
                "-tb", str(int(threads)),
                "-c", str(int(ctx_size)),
                "-b", str(batch_size),
                "-ub", str(ubatch_size),
                "-fa", str(flash_attn)
            ]
            if kv_cache in ["q8_0", "q4_0"]:
                additional_args.extend(["-ctk", kv_cache, "-ctv", kv_cache])
            for token in stop_tokens:
                additional_args.extend(["-r", token])

            # Fast path: keep model warm in persistent llama-server when available
            if os.path.exists(server_path):
                port = _ensure_llama_server(model_path, threads, ctx_size, flash_attn, kv_cache, cancel_token=cancel_token)
                if port:
                    try:
                        _run_server_completion(
                            port, model_filename, prompt, temperature, max_tokens,
                            stop_tokens, token_callback, done_callback, cancel_token
                        )
                        _arm_idle_timer(auto_unload_minutes)
                        return
                    except Exception as srv_err:
                        log_error("llama-server completion failed, falling back to subprocess: {0}".format(srv_err))
                        unload_model()

            if is_completion and session_id:
                cache_dir = _ensure_prompt_cache_dir()
                safe_session = re.sub(r'[^a-zA-Z0-9_-]', '_', str(session_id))
                safe_model = re.sub(r'[^a-zA-Z0-9_-]', '_', os.path.splitext(os.path.basename(model_filename))[0])
                cache_file = os.path.join(cache_dir, "{0}_{1}.bin".format(safe_session, safe_model))
                if os.path.exists(cache_file) and os.path.getsize(cache_file) == 0:
                    try:
                        os.remove(cache_file)
                    except OSError:
                        pass
                additional_args.extend(["--prompt-cache", cache_file, "--prompt-cache-all"])
            
            if is_completion:
                args = [
                    cli_path,
                    "-m", model_path,
                    "-p", prompt,
                    "--temp", str(float(temperature)),
                    "-n", str(int(max_tokens)),
                    "-no-cnv",
                    "--no-display-prompt",
                    "--simple-io"
                ]
            else:
                args = [
                    cli_path,
                    "-m", model_path,
                    "-p", prompt,
                    "--temp", str(float(temperature)),
                    "-n", str(int(max_tokens)),
                    "--no-display-prompt",
                    "-st",
                    "--simple-io"
                ]
            args.extend(additional_args)

            env = _build_llama_env()

            if cancel_token.is_set():
                _emit_done(done_callback, ok=False, error_message="Inference canceled")
                return

            preexec = _preexec_set_pdeathsig if sys.platform.startswith("linux") else None
            process = subprocess.Popen(
                args,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                universal_newlines=True,
                bufsize=1,
                env=env,
                preexec_fn=preexec,
                encoding="utf-8",
                errors="replace"
            )
            _register_process(process)
            log_info("Inference engine launched successfully, starting stdout read loop")

            stderr_lines = []
            def log_stderr():
                try:
                    for line in process.stderr:
                        stderr_lines.append(line)
                except Exception:
                    pass

            stderr_thread = threading.Thread(target=log_stderr)
            stderr_thread.daemon = True
            stderr_thread.start()

            output_buffer = ""
            has_emitted_content = False

            if "deepseek-r1" in model_filename.lower():
                _emit_token(token_callback, "<think>\n")
                has_emitted_content = True

            chunk_buffer = ""
            while True:
                if cancel_token.is_set():
                    break
                char = process.stdout.read(1)
                if not char:
                    break

                output_buffer += char

                if len(output_buffer) > 20:
                    safe_char = output_buffer[0]
                    output_buffer = output_buffer[1:]
                    if not has_emitted_content:
                        if safe_char.strip() == "":
                            continue
                        has_emitted_content = True
                    chunk_buffer += safe_char
                    should_emit = (
                        len(chunk_buffer) >= 20 or
                        safe_char in ("\n", "\r") or
                        (safe_char in (".", "!", "?", ":", ";") and len(chunk_buffer) >= 6) or
                        (safe_char in (" ", "\t") and len(chunk_buffer) >= 12)
                    )
                    if should_emit:
                        _emit_token(token_callback, chunk_buffer)
                        chunk_buffer = ""

            if not cancel_token.is_set():
                if chunk_buffer:
                    _emit_token(token_callback, chunk_buffer)
                    chunk_buffer = ""

                if output_buffer:
                    if not has_emitted_content:
                        output_buffer = output_buffer.lstrip()
                    for marker in (" [end of text]", "[end of text]", "<|im_end|>", "</im_end>", "<|eot_id|>", "<end_of_turn>", "<|end|>", "</s>"):
                        output_buffer = output_buffer.replace(marker, "")
                    if "llama_completion:" in output_buffer:
                        output_buffer = output_buffer.split("llama_completion:")[0]
                    if "saving final output to session file" in output_buffer:
                        output_buffer = output_buffer.split("saving final output to session file")[0]
                    output_buffer = output_buffer.rstrip()
                    if output_buffer:
                        log_debug("Emitting remaining buffer content: {0}".format(repr(output_buffer)))
                        _emit_token(token_callback, output_buffer)

            log_debug("Waiting for process to exit")
            exit_code = process.wait()
            stderr_thread.join(timeout=1.0)
            log_info("Process exited with code {0}".format(exit_code))
            if exit_code != 0:
                error_msg = "".join(stderr_lines).strip()
                if not error_msg:
                    error_msg = "Process exited with status {0}".format(exit_code)
                _emit_done(done_callback, ok=False, error_message=error_msg)
                return

            _emit_done(done_callback, ok=True, error_message="")
        except Exception as error:  # pragma: no cover - exercised from app runtime
            log_error("Exception in run_inference: {0}".format(error))
            _terminate_process(process)
            _emit_done(done_callback, ok=False, error_message=str(error))
        finally:
            with INFERENCE_LOCK:
                ACTIVE_TOKENS.discard(cancel_token)
            if process is not None:
                if process.stdout is not None and hasattr(process.stdout, "close"):
                    process.stdout.close()
                if process.stderr is not None and hasattr(process.stderr, "close"):
                    process.stderr.close()
            _unregister_process(process)

    thread = threading.Thread(target=worker)
    thread.daemon = True
    thread.start()
    return True


def stop_all_inference():
    with INFERENCE_LOCK:
        for token in ACTIVE_TOKENS:
            token.set()
        processes = list(ACTIVE_PROCESSES)

    for process in processes:
        _terminate_process(process)

atexit.register(stop_all_inference)
atexit.register(unload_model)


def import_local_model_thread(file_url, request_id):
    try:
        parsed = urllib.parse.urlparse(file_url)
        source_path = urllib.request.url2pathname(parsed.path) if parsed.scheme == "file" else file_url

        if not os.path.exists(source_path):
            log_error("Import local model failed: source path '{0}' does not exist (original url: '{1}')".format(source_path, file_url))
            _send_event("import_error", {
                "requestId": request_id,
                "error": "Source file does not exist at: {0}".format(source_path)
            })
            return

        if not source_path.lower().endswith(".gguf"):
            _send_event("import_error", {
                "requestId": request_id,
                "error": "Only .gguf files are supported"
            })
            return

        filename = os.path.basename(source_path)
        if filename.lower().startswith("mmproj"):
            _send_event("import_error", {
                "requestId": request_id,
                "error": "Multimodal projector files (mmproj-*.gguf) cannot be loaded as standalone language models. Please download an instruct or chat model."
            })
            return
        dest_dir = _ensure_models_dir()
        dest_path = os.path.join(dest_dir, filename)

        if os.path.exists(dest_path):
            _send_event("import_error", {
                "requestId": request_id,
                "error": "Model with this filename already exists in application storage"
            })
            return

        total_size = os.path.getsize(source_path)

        _send_event("import_start", {
            "requestId": request_id,
            "filename": filename,
            "totalSize": total_size
        })

        shutil.copyfile(source_path, dest_path)

        # Cleanup if the file is in incoming/temp directory (from Content Hub)
        is_incoming = "incoming" in source_path or "/tmp/" in source_path
        if is_incoming:
            try:
                os.remove(source_path)
            except OSError:
                pass

        _send_event("import_complete", {
            "requestId": request_id,
            "filename": filename
        })

    except Exception as e:
        log_error("Error importing model: " + str(e))
        _send_event("import_error", {
            "requestId": request_id,
            "error": str(e)
        })


def import_local_model(file_url):
    request_id = "import-" + str(int(time.time()))
    thread = threading.Thread(
        target=import_local_model_thread,
        args=(file_url, request_id),
        daemon=True
    )
    thread.start()
    return request_id


def list_hf_gguf_files(repo):
    clean_repo = str(repo or "").strip().strip("/")
    if "/" not in clean_repo or len(clean_repo.split("/")) != 2:
        return {
            "ok": False,
            "error": 'Repo must look like "owner/name", e.g. bartowski/Qwen2.5-0.5B-Instruct-GGUF',
            "files": [],
        }
    api_url = "https://huggingface.co/api/models/{0}".format(clean_repo)
    try:
        req = urllib.request.Request(api_url, headers={"User-Agent": "UTGPT/0.1"})
        with _urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            msg = "This repo is gated or private. Use a public *-GGUF mirror instead."
        elif e.code == 404:
            msg = "Hugging Face repo not found (404). Check the repo id."
        else:
            msg = "Hugging Face API error ({0}).".format(e.code)
        return {"ok": False, "error": msg, "files": []}
    except Exception as e:
        return {"ok": False, "error": str(e), "files": []}

    siblings = data.get("siblings") or []
    gguf_files = [
        s.get("rfilename", "")
        for s in siblings
        if isinstance(s, dict)
        and str(s.get("rfilename", "")).lower().endswith(".gguf")
        and "/" not in str(s.get("rfilename", ""))
    ]

    def _quant_rank(fname):
        low = fname.lower()
        if "q4_k_m" in low:
            return 0
        if "q4" in low:
            return 1
        if "q5" in low:
            return 2
        if "q8" in low:
            return 3
        return 4

    gguf_files.sort(key=lambda f: (_quant_rank(f), f.lower()))
    if not gguf_files:
        return {"ok": False, "error": "No .gguf files found in that repo.", "files": []}

    items = []
    for fname in gguf_files:
        encoded_file = urllib.parse.quote(fname, safe="/")
        items.append({
            "filename": fname,
            "url": "https://huggingface.co/{0}/resolve/main/{1}".format(clean_repo, encoded_file),
        })
    return {"ok": True, "repo": clean_repo, "files": items}


def download_model_from_url(url, display_name="", request_id=None):
    clean_url = str(url or "").strip()
    if not re.match(r"^https://", clean_url, re.IGNORECASE):
        return {"ok": False, "error": "Enter a direct https:// link to a .gguf file."}
    path_part = clean_url.split("?")[0].split("#")[0]
    base_name = path_part.split("/")[-1]
    if not base_name.lower().endswith(".gguf"):
        return {"ok": False, "error": "URL must point directly to a .gguf file."}

    name = str(display_name or "").strip() or base_name
    req_id = request_id or ("url-download-" + str(int(time.time() * 1000)))
    started = download_model(name, clean_url, req_id)
    return {
        "ok": bool(started),
        "name": name,
        "filename": base_name,
        "url": clean_url,
        "requestId": req_id,
    }


def _ensure_exports_dir():
    primary = os.path.expanduser("~/.local/share/utgpt.surajyadav/exports")
    try:
        os.makedirs(primary, exist_ok=True)
        return primary
    except OSError:
        fallback = os.path.join("/tmp", "utgpt_exports")
        os.makedirs(fallback, exist_ok=True)
        return fallback


def _sanitize_export_name(title):
    clean = re.sub(r"[^a-zA-Z0-9_-]+", "-", str(title or "").lower()).strip("-")[:32]
    return clean or "chat"


def export_session(session_id, fmt="markdown"):
    if not session_id:
        return {"ok": False, "error": "No active session to export."}
    messages = load_chat_history(session_id)
    if not messages:
        return {"ok": False, "error": "Session has no messages to export."}

    sessions = get_sessions()
    title = "UTGPT Chat"
    for s in sessions:
        if s.get("id") == session_id:
            title = s.get("title") or title
            break

    fmt_clean = str(fmt or "markdown").lower().strip()
    ext = "md" if fmt_clean == "markdown" else ("json" if fmt_clean == "json" else "txt")

    if fmt_clean == "json":
        content = json.dumps({"id": session_id, "title": title, "messages": messages}, indent=2, ensure_ascii=False)
    elif fmt_clean == "text":
        lines = ["=== {0} ===".format(title), ""]
        for m in messages:
            role = str(m.get("role", "user")).capitalize()
            lines.append("[{0}]:".format(role))
            if m.get("image_path"):
                lines.append("[Image: {0}]".format(os.path.basename(m["image_path"])))
            lines.append(m.get("text", ""))
            lines.append("")
        content = "\n".join(lines)
    else:
        lines = ["# {0}".format(title), "", "---", ""]
        for m in messages:
            role = "User" if m.get("role") == "user" else "Assistant"
            lines.append("### {0}".format(role))
            lines.append("")
            if m.get("image_path"):
                lines.append("*[Attached image: {0}]*".format(os.path.basename(m["image_path"])))
                lines.append("")
            lines.append(m.get("text", ""))
            lines.append("")
        content = "\n".join(lines)

    exports_dir = _ensure_exports_dir()
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    fname = "{0}-{1}.{2}".format(_sanitize_export_name(title), stamp, ext)
    out_path = os.path.join(exports_dir, fname)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(content)
    return {"ok": True, "path": out_path, "content": content, "format": fmt_clean}


def export_all_sessions():
    sessions = get_sessions()
    bundle = []
    for s in sessions:
        sid = s.get("id")
        if not sid:
            continue
        bundle.append({
            "id": sid,
            "title": s.get("title", "Chat"),
            "updated_at": s.get("updated_at", ""),
            "messages": load_chat_history(sid),
        })
    exports_dir = _ensure_exports_dir()
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    out_path = os.path.join(exports_dir, "utgpt-backup-{0}.json".format(stamp))
    content = json.dumps(bundle, indent=2, ensure_ascii=False)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(content)
    return {"ok": True, "path": out_path, "count": len(bundle)}


def import_sessions_json(file_url):
    parsed = urllib.parse.urlparse(str(file_url or ""))
    source_path = urllib.request.url2pathname(parsed.path) if parsed.scheme == "file" else str(file_url or "")
    if not source_path or not os.path.exists(source_path):
        return {"ok": False, "error": "Backup file not found.", "imported": 0}
    try:
        with open(source_path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except Exception as e:
        return {"ok": False, "error": "Invalid JSON backup: {0}".format(e), "imported": 0}

    if isinstance(raw, dict):
        items = [raw]
    elif isinstance(raw, list):
        items = raw
    else:
        return {"ok": False, "error": "Unsupported backup format.", "imported": 0}

    existing_titles_times = {(s.get("title"), s.get("created_at")) for s in get_sessions()}
    imported = 0
    with _get_db_context() as conn:
        cursor = conn.cursor()
        for entry in items:
            if not isinstance(entry, dict):
                continue
            msgs = entry.get("messages")
            if not isinstance(msgs, list) or not msgs:
                continue
            title = str(entry.get("title") or "Imported Chat")[:60]
            created_at = entry.get("created_at") or entry.get("createdAt") or time.time()
            try:
                created_at = float(created_at)
            except (ValueError, TypeError):
                created_at = time.time()
            if (title, created_at) in existing_titles_times:
                continue
            cursor.execute("INSERT INTO sessions (title, created_at) VALUES (?, ?)", (title, created_at))
            new_sid = cursor.lastrowid
            for m in msgs:
                if not isinstance(m, dict):
                    continue
                role = str(m.get("role") or "user")
                text = m.get("text") if "text" in m else m.get("content", "")
                ts = m.get("timestamp") or created_at
                try:
                    ts = float(ts)
                except (ValueError, TypeError):
                    ts = created_at
                sources = m.get("sources") or ""
                if not isinstance(sources, str):
                    sources = json.dumps(sources)
                img_path = str(m.get("image_path") or "")
                cursor.execute(
                    "INSERT INTO messages (session_id, role, text, timestamp, sources, image_path) VALUES (?, ?, ?, ?, ?, ?)",
                    (new_sid, role, str(text or ""), ts, sources, img_path),
                )
            existing_titles_times.add((title, created_at))
            imported += 1
        conn.commit()
    return {"ok": True, "imported": imported}


def get_release_notes():
    import json
    rel_notes_path = os.path.join(APP_DIR, "assets", "release_notes.json")
    if os.path.isfile(rel_notes_path):
        try:
            with open(rel_notes_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            log_error("Failed to load release notes: {0}".format(e))

    return {
        "version": "0.1.0",
        "date": "2026-07-26",
        "title": "What's New in UTGPT",
        "subtitle": "Version 0.1.0 Release Notes",
        "features": []
    }


def initialize():
    _ensure_models_dir()
    init_db()
    if mirage_vision and hasattr(mirage_vision, "initialize_mirage"):
        try:
            mirage_vision.initialize_mirage()
        except Exception:
            pass
    global LLAMA_CLI_READY
    
    cli_path = get_llama_cli_path()
    completion_path = get_llama_completion_path()
    if is_binary_working(cli_path) and is_binary_working(completion_path):
        LLAMA_CLI_READY = True
    else:
        LLAMA_CLI_READY = False
        
    is_desktop = True
    if os.environ.get("APP_ID") or os.environ.get("LOMIRI_APP_LAUNCH_ENV"):
        is_desktop = False

    rel_notes = get_release_notes()
    app_version = rel_notes.get("version", "0.1.0")

    return {
        "ready": True,
        "modelsDir": MODELS_DIR,
        "llamaCliPath": get_llama_cli_path(),
        "llamaCliReady": LLAMA_CLI_READY,
        "debug": DEBUG_MODE,
        "isDesktop": is_desktop,
        "version": app_version,
        "releaseNotes": rel_notes
    }


