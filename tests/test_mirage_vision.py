"""
Unit tests for Mirage-based Visual Perception backend pipeline.
Tests formatting, caching, database persistence, prompt injection, and run_inference.
"""

import os
import sys
import json
import time
import tempfile
import sqlite3
import io
import unittest
from unittest.mock import patch, MagicMock

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKEND_DIR = os.path.join(ROOT_DIR, "backend")
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

import mirage_vision
import backend


class TestMirageVisionFormatting(unittest.TestCase):
    def test_full_perception_formatting(self):
        perception = {
            "scene": {
                "description": "Desk in a studio",
                "environment": "indoor",
                "lighting": "warm desk lamp"
            },
            "visible_text": [
                {"text": "Ubuntu Touch", "confidence": 0.98},
                {"text": "UTGPT", "confidence": 0.92}
            ],
            "detected_objects": [
                {
                    "name": "smartphone",
                    "attributes": {"color": "black", "material": "glass"},
                    "box_2d": [500, 500, 600, 600]
                },
                {
                    "name": "coffee mug",
                    "attributes": ["white", "ceramic"],
                    "position": "top-right"
                }
            ],
            "spatial_relationships": [
                {"subject": "smartphone", "relation": "next to", "object": "coffee mug"}
            ]
        }

        output = mirage_vision.format_visual_observation(perception)
        self.assertIn("[Visual Observation]", output)
        self.assertIn("[End Visual Observation]", output)
        self.assertIn("Scene: Desk in a studio", output)
        self.assertIn("Visible Text (OCR):", output)
        self.assertIn('- "Ubuntu Touch" (confidence: 0.98)', output)
        self.assertIn('- "UTGPT" (confidence: 0.92)', output)
        self.assertIn("Detected Objects:", output)
        self.assertIn("- smartphone (black, glass, center)", output)
        self.assertIn("- coffee mug (white, ceramic, top-right)", output)
        self.assertIn("Spatial Relationships:", output)
        self.assertIn("- smartphone next to coffee mug", output)

    def test_scene_only_formatting(self):
        perception = {
            "scene": "A scenic mountain vista under blue sky"
        }
        output = mirage_vision.format_visual_observation(perception)
        self.assertIn("[Visual Observation]", output)
        self.assertIn("Scene: A scenic mountain vista under blue sky", output)
        self.assertNotIn("Visible Text (OCR):", output)
        self.assertNotIn("Detected Objects:", output)
        self.assertNotIn("Spatial Relationships:", output)
        self.assertIn("[End Visual Observation]", output)

    def test_empty_perception_formatting(self):
        self.assertEqual(mirage_vision.format_visual_observation({}), "")
        self.assertEqual(mirage_vision.format_visual_observation(None), "")

    def test_json_string_input(self):
        data = {"scene": "A bowl of red apples"}
        json_str = json.dumps(data)
        output = mirage_vision.format_visual_observation(json_str)
        self.assertIn("Scene: A bowl of red apples", output)

    def test_bbox_to_position(self):
        # [ymin, xmin, ymax, xmax]
        self.assertEqual(mirage_vision._bbox_to_position([100, 100, 200, 200]), "top-left")
        self.assertEqual(mirage_vision._bbox_to_position([100, 450, 200, 550]), "top-center")
        self.assertEqual(mirage_vision._bbox_to_position([100, 800, 200, 900]), "top-right")
        self.assertEqual(mirage_vision._bbox_to_position([450, 100, 550, 200]), "center-left")
        self.assertEqual(mirage_vision._bbox_to_position([450, 450, 550, 550]), "center")
        self.assertEqual(mirage_vision._bbox_to_position([450, 800, 550, 900]), "center-right")
        self.assertEqual(mirage_vision._bbox_to_position([800, 100, 900, 200]), "bottom-left")
        self.assertEqual(mirage_vision._bbox_to_position([800, 450, 900, 550]), "bottom-center")
        self.assertEqual(mirage_vision._bbox_to_position([800, 800, 900, 900]), "bottom-right")


class TestMirageVisionInferenceAndFallback(unittest.TestCase):
    def setUp(self):
        mirage_vision.clear_perception_cache()
        self.test_dir = tempfile.mkdtemp()
        self.test_image = os.path.join(self.test_dir, "test.png")
        # Create a small valid 1x1 PNG
        png_1x1 = (
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
            b"\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\rIDATx\x9cc`\x00\x00\x00"
            b"\x02\x00\x01H\xaf\xa4q\x00\x00\x00\x00IEND\xaeB`\x82"
        )
        with open(self.test_image, "wb") as f:
            f.write(png_1x1)

    def tearDown(self):
        mirage_vision.set_mirage_instance(None)
        mirage_vision.clear_perception_cache()
        if os.path.exists(self.test_dir):
            for fname in os.listdir(self.test_dir):
                os.remove(os.path.join(self.test_dir, fname))
            os.rmdir(self.test_dir)

    def test_fallback_perception_on_valid_image(self):
        mirage_vision.set_mirage_instance(None)
        perception = mirage_vision.describe_image(self.test_image)
        self.assertIsInstance(perception, dict)
        self.assertIn("scene", perception)
        self.assertIn("description", perception["scene"])
        obs = mirage_vision.get_image_perception(self.test_image)
        self.assertIn("[Visual Observation]", obs)
        self.assertIn("[End Visual Observation]", obs)

    def test_mock_cactus_mirage(self):
        mock_mirage = MagicMock()
        mock_mirage.describe.return_value = {
            "scene": {"description": "A notebook and pen", "environment": "indoor", "lighting": "soft"},
            "visible_text": [{"text": "Hello World", "confidence": 0.99}],
            "detected_objects": [
                {"name": "notebook", "attributes": {"color": "blue"}, "position": "center"}
            ],
            "spatial_relationships": []
        }
        mirage_vision.set_mirage_instance(mock_mirage)
        obs = mirage_vision.get_image_perception(self.test_image)
        self.assertIn("A notebook and pen", obs)
        self.assertIn("Hello World", obs)
        self.assertIn("notebook (blue, center)", obs)
        mock_mirage.describe.assert_called_once_with(os.path.abspath(self.test_image))

    def test_nonexistent_image_returns_empty(self):
        obs = mirage_vision.get_image_perception("/nonexistent/image.png")
        self.assertEqual(obs, "")


class TestMirageVisionCaching(unittest.TestCase):
    def setUp(self):
        mirage_vision.clear_perception_cache()
        self.test_dir = tempfile.mkdtemp()
        self.img1 = os.path.join(self.test_dir, "img1.jpg")
        with open(self.img1, "wb") as f:
            f.write(b"sample image bytes for caching test")

    def tearDown(self):
        mirage_vision.set_mirage_instance(None)
        mirage_vision.clear_perception_cache()
        if os.path.exists(self.test_dir):
            for fname in os.listdir(self.test_dir):
                os.remove(os.path.join(self.test_dir, fname))
            os.rmdir(self.test_dir)

    def test_caching_avoids_repeated_inference(self):
        mock_mirage = MagicMock()
        mock_mirage.describe.return_value = {
            "scene": {"description": "Cached scene analysis"}
        }
        mirage_vision.set_mirage_instance(mock_mirage)

        obs1 = mirage_vision.get_image_perception(self.img1)
        self.assertEqual(mock_mirage.describe.call_count, 1)
        self.assertEqual(mirage_vision.get_cached_perception_count(), 1)

        # Second call for the same file should hit cache
        obs2 = mirage_vision.get_image_perception(self.img1)
        self.assertEqual(mock_mirage.describe.call_count, 1)
        self.assertEqual(obs1, obs2)

        # Clear cache and verify inference runs again
        mirage_vision.clear_perception_cache()
        self.assertEqual(mirage_vision.get_cached_perception_count(), 0)
        obs3 = mirage_vision.get_image_perception(self.img1)
        self.assertEqual(mock_mirage.describe.call_count, 2)
        self.assertEqual(obs1, obs3)


class TestDatabaseImagePersistence(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.db_path = os.path.join(self.test_dir, "test_chat.db")
        self.orig_db_path = backend.DB_PATH
        self.orig_initialized = backend.DB_INITIALIZED
        backend.DB_PATH = self.db_path
        backend.DB_INITIALIZED = False

    def tearDown(self):
        backend.DB_PATH = self.orig_db_path
        backend.DB_INITIALIZED = self.orig_initialized
        if os.path.exists(self.test_dir):
            for fname in os.listdir(self.test_dir):
                try:
                    os.remove(os.path.join(self.test_dir, fname))
                except OSError:
                    pass
            os.rmdir(self.test_dir)

    def test_init_db_creates_image_path_column(self):
        backend.init_db()
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute("PRAGMA table_info(messages)")
            cols = [r[1] for r in cursor.fetchall()]
            self.assertIn("image_path", cols)

    def test_migration_adds_image_path_column(self):
        # Create older schema without image_path
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("""
                CREATE TABLE messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    role TEXT NOT NULL,
                    text TEXT NOT NULL,
                    timestamp REAL NOT NULL,
                    sources TEXT DEFAULT ''
                )
            """)
            conn.execute("""
                CREATE TABLE sessions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    created_at REAL NOT NULL
                )
            """)

        backend.init_db()
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            cursor.execute("PRAGMA table_info(messages)")
            cols = [r[1] for r in cursor.fetchall()]
            self.assertIn("image_path", cols)

    def test_add_and_load_chat_message_with_image(self):
        backend.init_db()
        sess_id = backend.add_chat_message(
            "user", "Describe this photo", session_id=None, sources="", image_path="/path/to/photo.jpg"
        )
        backend.add_chat_message(
            "assistant", "This photo shows a mountain.", session_id=sess_id, sources="", image_path=""
        )

        history = backend.load_chat_history(sess_id)
        self.assertEqual(len(history), 2)
        self.assertEqual(history[0]["role"], "user")
        self.assertEqual(history[0]["text"], "Describe this photo")
        self.assertEqual(history[0]["image_path"], "/path/to/photo.jpg")
        self.assertEqual(history[1]["role"], "assistant")
        self.assertEqual(history[1]["image_path"], "")


class TestPromptInjectionWithVision(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.img_file = os.path.join(self.test_dir, "desk.jpg")
        with open(self.img_file, "wb") as f:
            f.write(b"desk photo data")

    def tearDown(self):
        mirage_vision.set_mirage_instance(None)
        mirage_vision.clear_perception_cache()
        if os.path.exists(self.test_dir):
            for fname in os.listdir(self.test_dir):
                os.remove(os.path.join(self.test_dir, fname))
            os.rmdir(self.test_dir)

    def test_prompt_injection_includes_visual_observation(self):
        mock_mirage = MagicMock()
        mock_mirage.describe.return_value = {
            "scene": {"description": "A wooden desk with a laptop", "lighting": "natural light"},
            "visible_text": [{"text": "Terminal", "confidence": 0.95}],
            "detected_objects": [
                {"name": "laptop", "attributes": {"color": "gray"}, "position": "center"}
            ],
            "spatial_relationships": []
        }
        mirage_vision.set_mirage_instance(mock_mirage)

        prompt, boundary = backend.get_prompt_and_boundary(
            model_filename="Meta-Llama-3-8B-Instruct.gguf",
            current_query="What is on the desk?",
            recent_history=[],
            context_msgs=[],
            image_path=self.img_file
        )

        self.assertIn("You have on-device visual perception enabled", prompt)
        self.assertIn("[Visual Observation]", prompt)
        self.assertIn("A wooden desk with a laptop", prompt)
        self.assertIn('Visible Text (OCR):', prompt)
        self.assertIn('- "Terminal" (confidence: 0.95)', prompt)
        self.assertIn("What is on the desk?", prompt)

    def test_prompt_injection_chatml(self):
        mock_mirage = MagicMock()
        mock_mirage.describe.return_value = {
            "scene": "A peaceful garden with blooming roses"
        }
        mirage_vision.set_mirage_instance(mock_mirage)

        prompt, boundary = backend.get_prompt_and_boundary(
            model_filename="Qwen2.5-3B-Instruct.gguf",
            current_query="How many flowers are visible?",
            recent_history=[],
            context_msgs=[],
            image_path=self.img_file
        )

        self.assertIn("<|im_start|>user\n", prompt)
        self.assertIn("You have on-device visual perception enabled", prompt)
        self.assertIn("A peaceful garden with blooming roses", prompt)
        self.assertIn("How many flowers are visible?", prompt)
        self.assertIn("<|im_start|>assistant\n", boundary)

    def test_nonexistent_image_no_grounding_injected(self):
        prompt, boundary = backend.get_prompt_and_boundary(
            model_filename="Meta-Llama-3-8B-Instruct.gguf",
            current_query="Hello",
            recent_history=[],
            context_msgs=[],
            image_path="/nonexistent/missing.jpg"
        )
        self.assertNotIn("You have on-device visual perception enabled", prompt)
        self.assertNotIn("[Visual Observation]", prompt)


class TestRunInferenceWithImage(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.img_file = os.path.join(self.test_dir, "input.jpg")
        with open(self.img_file, "wb") as f:
            f.write(b"inference test image")
        self.model_file = os.path.join(self.test_dir, "model.gguf")
        with open(self.model_file, "wb") as f:
            f.write(b"inference test model")
        self.cli_bin = os.path.join(self.test_dir, "llama-cli")
        with open(self.cli_bin, "w") as f:
            f.write("fake bin")

    def tearDown(self):
        mirage_vision.set_mirage_instance(None)
        mirage_vision.clear_perception_cache()
        if os.path.exists(self.test_dir):
            for fname in os.listdir(self.test_dir):
                os.remove(os.path.join(self.test_dir, fname))
            os.rmdir(self.test_dir)

    def test_run_inference_passes_image_path_keyword(self):
        mock_proc = MagicMock()
        mock_proc.stdout.read.side_effect = ["o", "k", ""]
        mock_proc.stderr = MagicMock()
        mock_proc.stderr.__iter__.return_value = []
        mock_proc.wait.return_value = 0

        mock_prompt = MagicMock(return_value=("fake_prompt", "fake_boundary"))
        with patch.object(backend, "get_prompt_and_boundary", mock_prompt), \
             patch.object(backend, "_ensure_models_dir", return_value=self.test_dir), \
             patch.object(backend, "get_llama_completion_path", return_value=self.cli_bin), \
             patch.object(backend, "get_llama_cli_path", return_value=self.cli_bin), \
             patch.object(backend.subprocess, "Popen", return_value=mock_proc):

            done_cb = MagicMock()
            backend.run_inference(
                "model.gguf",
                "What is this?",
                0.7,
                128,
                "tok_cb",
                done_cb,
                "session-1",
                image_path=self.img_file
            )

            time.sleep(0.08)
            self.assertEqual(done_cb.call_count, 1)

    def test_run_inference_passes_image_in_user_message_dict(self):
        mock_proc = MagicMock()
        mock_proc.stdout.read.side_effect = ["d", "o", "n", "e", ""]
        mock_proc.stderr = MagicMock()
        mock_proc.stderr.__iter__.return_value = []
        mock_proc.wait.return_value = 0

        events = []
        def fake_send(ev, payload):
            events.append((ev, payload))

        with patch.object(backend, "_send_event", side_effect=fake_send), \
             patch.object(backend, "_ensure_models_dir", return_value=self.test_dir), \
             patch.object(backend, "get_prompt_and_boundary", return_value=("test_prompt", "boundary")), \
             patch.object(backend, "get_llama_completion_path", return_value=self.cli_bin), \
             patch.object(backend, "get_llama_cli_path", return_value=self.cli_bin), \
             patch.object(backend.subprocess, "Popen", return_value=mock_proc):

            done_cb = MagicMock()
            backend.run_inference(
                "model.gguf",
                {"content": "Tell me about this image", "image_path": self.img_file},
                0.7,
                128,
                "req-123",
                done_cb
            )

            time.sleep(0.08)
            perception_events = [ev for ev in events if ev[0] == "visual_perception_status"]
            self.assertTrue(len(perception_events) >= 2)
            self.assertEqual(perception_events[0][1]["phase"], "started")
            self.assertEqual(perception_events[-1][1]["phase"], "finished")


    def test_mirage_status_and_lifecycle(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            model_file = os.path.join(tmp_dir, "mirage.cact")
            with patch.object(mirage_vision, "MIRAGE_DIR", tmp_dir), \
                 patch.object(mirage_vision, "MIRAGE_MODEL_FILE", model_file), \
                 patch.object(mirage_vision, "get_mirage_model_path", return_value=model_file), \
                 patch.object(mirage_vision, "_MIRAGE_INSTANCE", None), \
                 patch.object(mirage_vision, "_MIRAGE_DOWNLOADING", False), \
                 patch.object(mirage_vision, "_MIRAGE_ERROR", ""):

                status = mirage_vision.get_mirage_status()
                self.assertEqual(status["status"], "not_downloaded")
                self.assertFalse(status["downloaded"])
                self.assertFalse(mirage_vision.is_mirage_ready())

                # Create model file (>1MB)
                with open(model_file, "wb") as f:
                    f.write(b"0" * (1024 * 1024 + 10))

                status = mirage_vision.get_mirage_status()
                self.assertEqual(status["status"], "ready")
                self.assertTrue(status["downloaded"])
                self.assertTrue(mirage_vision.is_mirage_ready())
                self.assertGreater(status["size_mb"], 0.9)

                # Delete model
                mirage_vision.delete_mirage_model()
                self.assertFalse(os.path.exists(model_file))
                status = mirage_vision.get_mirage_status()
                self.assertEqual(status["status"], "not_downloaded")

    def test_vision_disabled_skips_perception(self):
        obs = mirage_vision.get_image_perception(self.img_file, vision_enabled=False)
        self.assertEqual(obs, "")

    def test_prompt_injection_respects_vision_enabled(self):
        prompt, _ = backend.get_prompt_and_boundary(
            "smollm2-1.7b-instruct.gguf",
            "What is this?",
            [],
            [],
            image_path=self.img_file,
            vision_enabled=False
        )
        self.assertNotIn("[Visual Observation]", prompt)
        self.assertIn("What is this?", prompt)

        prompt_enabled, _ = backend.get_prompt_and_boundary(
            "smollm2-1.7b-instruct.gguf",
            "What is this?",
            [],
            [],
            image_path=self.img_file,
            vision_enabled=True
        )
        self.assertIn("[Visual Observation]", prompt_enabled)

    def test_download_mirage_multi_mirror_fallback(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            model_file = os.path.join(tmp_dir, "mirage.cact")
            events = []

            def fake_emit(ev, payload):
                events.append((ev, payload))

            call_count = [0]
            mock_data = b"M" * (1024 * 1024 + 500)

            def fake_urlopen(req, timeout=60):
                call_count[0] += 1
                if call_count[0] == 1:
                    raise mirage_vision.urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, None)
                mock_resp = MagicMock()
                mock_resp.headers = {"Content-Length": str(len(mock_data))}
                chunks = [mock_data[i:i + 65536] for i in range(0, len(mock_data), 65536)] + [b""]
                mock_resp.read.side_effect = chunks
                mock_resp.__enter__.return_value = mock_resp
                mock_resp.__exit__.return_value = False
                return mock_resp

            with patch.object(mirage_vision, "MIRAGE_DIR", tmp_dir), \
                 patch.object(mirage_vision, "MIRAGE_MODEL_FILE", model_file), \
                 patch.object(mirage_vision, "_EVENT_CALLBACK", fake_emit), \
                 patch.object(mirage_vision.urllib.request, "urlopen", side_effect=fake_urlopen):

                test_mirrors = [
                    "https://github.com/suraj-yadav0/utgpt/releases/download/v1.0.0/mirage.cact",
                    "https://huggingface.co/Cactus-Compute/mirage/resolve/main/mirage.cact"
                ]

                mirage_vision.download_mirage_thread(test_mirrors)
                self.assertEqual(call_count[0], 2)
                self.assertTrue(os.path.exists(model_file))
                self.assertTrue(mirage_vision.is_mirage_ready())
                status = mirage_vision.get_mirage_status()
                self.assertEqual(status["status"], "ready")
                self.assertTrue(status["downloaded"])

    def test_stage_image_attachment_and_normalization(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            src_file = os.path.join(tmp_dir, "test image.png")
            with open(src_file, "wb") as f:
                f.write(b"PNG_DATA_SAMPLE")

            url = "file://" + src_file.replace(" ", "%20")
            staged = backend.stage_image_attachment(url)
            self.assertTrue(os.path.exists(staged))
            self.assertIn("test image.png", staged)

            # File content matches
            with open(staged, "rb") as f:
                self.assertEqual(f.read(), b"PNG_DATA_SAMPLE")

    def test_format_visual_observation_with_mirage_native_schema(self):
        sample_res = {
            "scene": {
                "background": "forest",
                "style": "photorealistic"
            },
            "objects": [
                {
                    "name": "red fox",
                    "bbox": [100, 200, 500, 600],
                    "position": "center",
                    "description": {
                        "color": "orange-red",
                        "posture": "sitting"
                    }
                }
            ],
            "text": [
                {"text": "Trail 4", "confidence": 0.95}
            ],
            "relations": [
                {"subject": "fox", "relation": "near", "object": "pine tree"}
            ],
            "reasoning": "lang: en | photorealistic scene of a fox in a forest | clear lighting"
        }
        obs = mirage_vision.format_visual_observation(sample_res)
        self.assertIn("[Visual Observation]", obs)
        self.assertIn("Scene: background: forest, style: photorealistic", obs)
        self.assertIn("red fox (orange-red, posture: sitting, center)", obs)
        self.assertIn('Visible Text (OCR):\n- "Trail 4" (confidence: 0.95)', obs)
        self.assertIn("Spatial Relationships:\n- fox near pine tree", obs)
        self.assertIn("Visual Analysis: photorealistic scene of a fox in a forest; clear lighting", obs)
        self.assertIn("[End Visual Observation]", obs)

    def test_find_libcactus_resolves_bundled_asset(self):
        lib = mirage_vision._find_libcactus()
        self.assertIsNotNone(lib)
        self.assertTrue(os.path.exists(lib))
        self.assertIn("libcactus.so", lib)

    def test_bundled_pillow_assets_present(self):
        root_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        assets_cactus = os.path.join(root_dir, "assets", "cactus")
        for arch, expected_machine in [("x86_64", 62), ("aarch64", 183)]:
            arch_dir = os.path.join(assets_cactus, arch)
            pil_dir = os.path.join(arch_dir, "PIL")
            libs_dir = os.path.join(arch_dir, "pillow.libs")
            self.assertTrue(os.path.isdir(pil_dir), f"Missing PIL dir for {arch}")
            self.assertTrue(os.path.isdir(libs_dir), f"Missing pillow.libs for {arch}")
            self.assertTrue(os.path.isfile(os.path.join(pil_dir, "__init__.py")), f"Missing __init__.py for {arch}")

            so_files = [f for f in os.listdir(pil_dir) if f.startswith("_imaging") and f.endswith(".so")]
            self.assertTrue(len(so_files) >= 1, f"No _imaging .so found in {pil_dir}")

            imaging_core = os.path.join(pil_dir, f"_imaging.cpython-312-{arch}-linux-gnu.so")
            self.assertTrue(os.path.isfile(imaging_core), f"Missing core {imaging_core}")
            with open(imaging_core, "rb") as f:
                header = f.read(20)
                self.assertEqual(header[:4], b"\x7fELF", f"Not an ELF binary: {imaging_core}")
                import struct
                machine = struct.unpack("<H", header[18:20])[0]
                self.assertEqual(machine, expected_machine, f"Machine type mismatch for {arch}")

    def test_mirage_describe_exception_fallback(self):
        mock_mirage = MagicMock()
        mock_mirage.describe.side_effect = RuntimeError("Engine execution failed")
        mirage_vision.set_mirage_instance(mock_mirage)
        with patch("sys.stderr", new_callable=io.StringIO):
            result = mirage_vision.describe_image(self.img_file)
        self.assertIsInstance(result, dict)
        self.assertIn("scene", result)
        self.assertIn("description", result["scene"])


if __name__ == "__main__":
    unittest.main()
