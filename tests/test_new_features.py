import io
import json
import os
import sys
import threading
import urllib.error
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir, "backend")))
import backend


def test_bound_recent_history_limits_messages_and_chars():
    msgs = [{"role": "user", "content": "x" * 1500} for _ in range(15)]
    bounded = backend._bound_recent_history(msgs, max_messages=12, max_chars=4000)
    assert len(bounded) == 2
    assert sum(len(m["content"]) for m in bounded) <= 4000


def test_list_hf_gguf_files_validates_repo_format():
    res = backend.list_hf_gguf_files("invalid-repo")
    assert res["ok"] is False
    assert "owner/name" in res["error"]


def test_list_hf_gguf_files_ranks_q4_k_m_first():
    payload = json.dumps({
        "siblings": [
            {"rfilename": "README.md"},
            {"rfilename": "model-Q8_0.gguf"},
            {"rfilename": "model-Q5_K_M.gguf"},
            {"rfilename": "model-Q4_K_M.gguf"},
            {"rfilename": "sub/nested.gguf"},
        ]
    }).encode("utf-8")

    mock_resp = MagicMock()
    mock_resp.read.return_value = payload
    mock_resp.__enter__.return_value = mock_resp

    with patch.object(backend, "_urlopen", return_value=mock_resp):
        res = backend.list_hf_gguf_files("bartowski/Test-GGUF")

    assert res["ok"] is True
    filenames = [item["filename"] for item in res["files"]]
    assert filenames == ["model-Q4_K_M.gguf", "model-Q5_K_M.gguf", "model-Q8_0.gguf"]
    assert res["files"][0]["url"].endswith("/bartowski/Test-GGUF/resolve/main/model-Q4_K_M.gguf")


def test_list_hf_gguf_files_handles_gated_and_missing():
    err_403 = urllib.error.HTTPError("https://huggingface.co", 403, "Forbidden", {}, None)
    with patch.object(backend, "_urlopen", side_effect=err_403):
        res = backend.list_hf_gguf_files("meta-llama/Llama-3")
    assert res["ok"] is False
    assert "gated" in res["error"].lower()

    err_404 = urllib.error.HTTPError("https://huggingface.co", 404, "Not Found", {}, None)
    with patch.object(backend, "_urlopen", side_effect=err_404):
        res = backend.list_hf_gguf_files("nobody/nothing")
    assert res["ok"] is False
    assert "404" in res["error"]


def test_download_model_from_url_validation_and_dispatch():
    bad_scheme = backend.download_model_from_url("http://example.com/a.gguf")
    assert bad_scheme["ok"] is False

    bad_ext = backend.download_model_from_url("https://example.com/model.bin")
    assert bad_ext["ok"] is False

    with patch.object(backend, "download_model", return_value=True) as mock_dl:
        ok = backend.download_model_from_url(
            "https://github.com/org/repo/releases/download/v1/qwen.gguf?download=1",
            display_name="Qwen Custom",
            request_id="req-1",
        )
    assert ok["ok"] is True
    assert ok["filename"] == "qwen.gguf"
    assert ok["name"] == "Qwen Custom"
    mock_dl.assert_called_once_with(
        "Qwen Custom",
        "https://github.com/org/repo/releases/download/v1/qwen.gguf?download=1",
        "req-1",
    )


def test_export_and_import_sessions_roundtrip(tmp_path, monkeypatch):
    db_path = tmp_path / "utgpt.db"
    export_dir = tmp_path / "exports"
    monkeypatch.setattr(backend, "DB_PATH", str(db_path))
    monkeypatch.setattr(backend, "DB_INITIALIZED", False)
    monkeypatch.setattr(backend, "_ensure_exports_dir", lambda: str(export_dir))
    export_dir.mkdir(parents=True, exist_ok=True)
    backend.init_db()

    sid = backend.add_chat_message("user", "Hello offline world")
    backend.add_chat_message("assistant", "Hi there!", session_id=sid)

    md_res = backend.export_session(sid, "markdown")
    assert md_res["ok"] is True
    assert os.path.exists(md_res["path"])
    assert "Hello offline world" in md_res["content"]

    txt_res = backend.export_session(sid, "text")
    assert txt_res["ok"] is True
    assert "[User]:" in txt_res["content"]

    backup = backend.export_all_sessions()
    assert backup["ok"] is True
    assert backup["count"] == 1

    # Import a LocalLLM-style JSON backup (uses `content` instead of `text`)
    sessions = backend.get_sessions()
    import_file = tmp_path / "localllm_backup.json"
    import_file.write_text(json.dumps([
        {
            "title": sessions[0]["title"],
            "created_at": sessions[0]["created_at"],  # duplicate should be skipped
            "messages": [{"role": "user", "content": "skip me"}],
        },
        {
            "title": "From LocalLLM",
            "created_at": 1700000000.0,
            "messages": [
                {"role": "user", "content": "What is 2+2?"},
                {"role": "assistant", "content": "4"},
            ],
        },
    ]), encoding="utf-8")

    imp = backend.import_sessions_json(import_file.as_uri())
    assert imp["ok"] is True
    assert imp["imported"] == 1
    new_sessions = [s for s in backend.get_sessions() if s["title"] == "From LocalLLM"]
    assert len(new_sessions) == 1
    msgs = backend.load_chat_history(new_sessions[0]["id"])
    assert len(msgs) == 2
    assert msgs[1]["text"] == "4"


def test_run_server_completion_streams_sse_and_strips_markers():
    sse_lines = [
        b'data: {"content": "  Hello"}\n',
        b'data: {"content": " world<|im_end|>"}\n',
        b'data: {"content": "", "stop": true}\n',
    ]
    mock_resp = MagicMock()
    mock_resp.__iter__.return_value = iter(sse_lines)
    mock_resp.__enter__.return_value = mock_resp

    tokens = []
    done_events = []
    cancel = threading.Event()

    with patch("urllib.request.urlopen", return_value=mock_resp):
        ok = backend._run_server_completion(
            port=18080,
            model_filename="qwen2.5-0.5b.gguf",
            prompt="Hi",
            temperature=0.7,
            max_tokens=128,
            stop_tokens=["<|im_end|>"],
            token_callback=tokens.append,
            done_callback=lambda ok, err="": done_events.append((ok, err)),
            cancel_token=cancel,
        )

    assert ok is True
    assert "".join(tokens) == "Hello world"
    assert done_events == [(True, "")]


def test_unload_model_clears_server_state():
    mock_proc = MagicMock()
    mock_proc.poll.return_value = None
    with backend._SERVER_LOCK:
        backend._SERVER_STATE["process"] = mock_proc
        backend._SERVER_STATE["port"] = 18080
        backend._SERVER_STATE["model_path"] = "/tmp/m.gguf"

    with patch.object(backend, "_terminate_process") as mock_term:
        assert backend.unload_model() is True
    mock_term.assert_called_once_with(mock_proc)
    status = backend.get_loaded_model_status()
    assert status["loaded"] is False
    assert status["model"] == ""


def test_ensure_llama_server_handles_non_executable_and_popen_error(tmp_path, monkeypatch):
    srv = tmp_path / "llama-server"
    srv.write_text("#!/bin/sh\nexit 0\n")
    srv.chmod(0o644)
    monkeypatch.setattr(backend, "get_llama_server_path", lambda: str(srv))

    with patch("subprocess.Popen", side_effect=PermissionError(13, "Permission denied")):
        port = backend._ensure_llama_server("/tmp/m.gguf", 4, 2048, "auto", "f16")
    assert port is None
    # Verify _ensure_llama_server attempted to make it executable
    assert os.access(str(srv), os.X_OK)


def test_url_reader_provider_extracts_plain_text():
    html = b"<html><head><title>Test Page</title><style>body{}</style></head><body><h1>Hello</h1><script>evil()</script><p>World</p></body></html>"
    mock_resp = MagicMock()
    mock_resp.read.return_value = html
    mock_resp.__enter__.return_value = mock_resp

    provider = backend.UrlReaderProvider()
    assert provider.can_handle("summarize https://example.com/post") is True
    with patch.object(backend, "_urlopen", return_value=mock_resp):
        items = provider.resolve("summarize https://example.com/post")
    assert len(items) == 1
    assert items[0]["title"] == "Test Page"
    assert "Hello" in items[0]["snippet"]
    assert "World" in items[0]["snippet"]
    assert "evil" not in items[0]["snippet"]


def test_retrieval_pipeline_stops_after_tier1_hit():
    mock_wiki = MagicMock()
    mock_wiki.name = "wikipedia"
    mock_wiki.can_handle.return_value = True
    mock_wiki.resolve.return_value = [{"title": "Python", "snippet": "A language", "url": "https://en.wikipedia.org/wiki/Python"}]

    mock_ddg = MagicMock()
    mock_ddg.name = "ddg_lite"
    mock_ddg.can_handle.return_value = True

    pipeline = backend.RetrievalPipeline(providers=[mock_wiki, mock_ddg])
    results = pipeline.resolve("Python", num_results=3)
    assert len(results) == 1
    mock_ddg.resolve.assert_not_called()


def test_user_role_context_stays_out_of_system_prompt():
    prompt, _ = backend.get_prompt_and_boundary(
        "qwen2.5-0.5b-instruct-q4_k_m.gguf",
        "What is the weather?",
        [],
        [{"role": "user", "text": "Real-time Web Search Results: Sunny 22C"}],
    )
    sys_block = prompt.split("<|im_end|>")[0]
    assert "Sunny 22C" not in sys_block
    assert "Sunny 22C" in prompt


def test_fetch_model_catalog_merges_bundled_models_over_stale_cache(tmp_path, monkeypatch):
    cache_file = tmp_path / "catalog.json"
    cache_file.write_text(json.dumps([
        {
            "name": "OldModel",
            "filename": "old-model.gguf",
            "size": "~500 MB",
            "url": "https://example.com/old-model.gguf",
        }
    ]), encoding="utf-8")

    monkeypatch.setattr(backend, "MODELS_DIR", str(tmp_path))
    with patch.object(backend.threading, "Thread") as mock_thread:
        mock_thread.return_value = MagicMock()
        catalog = backend.fetch_model_catalog()

    filenames = {item["filename"] for item in catalog}
    assert "old-model.gguf" in filenames
    assert "Qwen3-0.6B-Q4_K_M.gguf" in filenames



