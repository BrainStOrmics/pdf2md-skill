import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
PIPELINE_PATH = ROOT / "examples" / "pipeline.py"

spec = importlib.util.spec_from_file_location("pdf2md_pipeline", PIPELINE_PATH)
pipeline = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pipeline)


class PipelineTests(unittest.TestCase):
    def test_panel_prompt_uses_figure_rules_reference(self):
        expected = (ROOT / "references" / "figure_rules.md").read_text(encoding="utf-8")

        self.assertEqual(pipeline.load_panel_prompt(), expected)

    def test_full_image_name_uses_original_path_after_index_remap(self):
        renamed = {"pic_001.png": "Figure1_full.png"}

        self.assertEqual(
            pipeline.resolve_renamed_image(Path("pic_001.png"), renamed),
            "Figure1_full.png",
        )

    def test_import_does_not_force_offline_mode(self):
        code = f"""
import importlib.util
import os
spec = importlib.util.spec_from_file_location('pipeline_import_check', {str(PIPELINE_PATH)!r})
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
print(f"{{os.environ.get('HF_HUB_OFFLINE')}}|{{os.environ.get('TRANSFORMERS_OFFLINE')}}")
"""
        env = os.environ.copy()
        env.pop("HF_HUB_OFFLINE", None)
        env.pop("TRANSFORMERS_OFFLINE", None)

        result = subprocess.run(
            [sys.executable, "-X", "utf8", "-c", code],
            check=True,
            capture_output=True,
            text=True,
            env=env,
        )

        self.assertEqual(result.stdout.strip(), "None|None")

    def test_runtime_offline_setting_controls_model_download_mode(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "config.yaml"
            for offline, expected in ((False, None), (True, "1")):
                with self.subTest(offline=offline):
                    config_path.write_text(
                        "runtime:\n"
                        f"  offline: {str(offline).lower()}\n"
                        "vlm:\n"
                        "  model: test-model\n"
                        "  api_base: https://example.test/v1\n"
                        "  api_key: test-key\n",
                        encoding="utf-8",
                    )
                    config = pipeline.load_config(config_path)

                    with patch.dict(os.environ, {}, clear=True):
                        pipeline.configure_runtime(config)
                        self.assertEqual(os.environ.get("HF_HUB_OFFLINE"), expected)
                        self.assertEqual(os.environ.get("TRANSFORMERS_OFFLINE"), expected)

    def test_nonempty_output_directory_requires_overwrite(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            output_dir = Path(temp_dir) / "paper-with-csv"
            output_dir.mkdir()
            (output_dir / "old-result.txt").write_text("old", encoding="utf-8")

            with self.assertRaises(FileExistsError):
                pipeline.prepare_output_dir(output_dir, "paper", overwrite=False)

    def test_overwrite_cleans_only_pipeline_managed_outputs(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            output_dir = Path(temp_dir) / "paper-with-csv"
            images_dir = output_dir / "images"
            panels_dir = output_dir / "panels"
            images_dir.mkdir(parents=True)
            panels_dir.mkdir()
            (images_dir / "old.png").write_bytes(b"old")
            (panels_dir / "old.png").write_bytes(b"old")
            (output_dir / "panels_data.json").write_text("{}", encoding="utf-8")
            (output_dir / "descriptions.json").write_text("{}", encoding="utf-8")
            (output_dir / "paper_complete.md").write_text("old", encoding="utf-8")
            unrelated = output_dir / "keep.txt"
            unrelated.write_text("keep", encoding="utf-8")

            pipeline.prepare_output_dir(output_dir, "paper", overwrite=True)

            self.assertEqual(list(images_dir.iterdir()), [])
            self.assertEqual(list(panels_dir.iterdir()), [])
            self.assertFalse((output_dir / "panels_data.json").exists())
            self.assertFalse((output_dir / "descriptions.json").exists())
            self.assertFalse((output_dir / "paper_complete.md").exists())
            self.assertTrue(unrelated.exists())

    def test_help_omits_deprecated_batch_option(self):
        result = subprocess.run(
            [sys.executable, "-X", "utf8", str(PIPELINE_PATH), "--help"],
            check=True,
            capture_output=True,
            text=True,
        )

        self.assertNotIn("--batch", result.stdout)

    def test_vlm_request_uses_standard_payload_fields(self):
        class FakeResponse:
            def raise_for_status(self):
                return None

            def json(self):
                return {"choices": [{"message": {"content": "ok"}}]}

        with patch.dict(os.environ, {}, clear=True):
            with patch.object(pipeline.requests, "post", return_value=FakeResponse()) as post:
                pipeline.call_vlm(
                    img_b64="image-data",
                    prompt="describe",
                    model="test-model",
                    api_base="https://example.test/v1",
                    api_key="test-key",
                )

        payload = post.call_args.kwargs["json"]
        self.assertNotIn("enable_thinking", payload)

    def test_enable_thinking_config_controls_vlm_payload(self):
        class FakeResponse:
            def raise_for_status(self):
                return None

            def json(self):
                return {"choices": [{"message": {"content": "ok"}}]}

        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "config.yaml"
            config_path.write_text(
                "runtime:\n"
                "  offline: false\n"
                "vlm:\n"
                "  model: test-model\n"
                "  api_base: https://example.test/v1\n"
                "  api_key: test-key\n"
                "  enable_thinking: false\n",
                encoding="utf-8",
            )
            config = pipeline.load_config(config_path)

            with patch.dict(os.environ, {}, clear=True):
                pipeline.configure_runtime(config)
                with patch.object(pipeline.requests, "post", return_value=FakeResponse()) as post:
                    pipeline.call_vlm(
                        img_b64="image-data",
                        prompt="describe",
                        model="test-model",
                        api_base="https://example.test/v1",
                        api_key="test-key",
                    )

        self.assertIs(post.call_args.kwargs["json"]["enable_thinking"], False)

    def test_build_docling_converter_uses_lightweight_pypdfium_options(self):
        from docling.backend.pypdfium2_backend import PyPdfiumDocumentBackend
        from docling.datamodel.base_models import InputFormat

        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("PDF2MD_DOCLING_BACKEND", None)
            converter = pipeline.build_docling_converter()

        pdf_opt = converter.format_to_options[InputFormat.PDF]
        opts = pdf_opt.pipeline_options
        self.assertIs(opts.generate_picture_images, False)
        self.assertIs(opts.generate_page_images, False)
        self.assertEqual(opts.images_scale, 1.0)
        self.assertIs(pdf_opt.backend, PyPdfiumDocumentBackend)

    def test_extract_picture_images_with_fitz_crops_at_500_dpi(self):
        import fitz
        from PIL import Image

        class _FakeBBox:
            def __init__(self, left, top, right, bottom):
                self.l = left
                self.t = top
                self.r = right
                self.b = bottom

            def to_top_left_origin(self, page_height):
                return _FakeBBox(self.l, page_height - self.t, self.r, page_height - self.b)

        class _FakeProv:
            page_no = 1
            bbox = _FakeBBox(72.0, 216.0, 216.0, 144.0)

        class _FakePicture:
            prov = [_FakeProv()]

            def get_image(self, doc=None):
                raise AssertionError("Docling picture.get_image should not be used when bbox is present")

        class _FakeDoc:
            pictures = [_FakePicture()]

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            pdf_path = root / "sample.pdf"
            out_dir = root / "out"
            pdf = fitz.open()
            page = pdf.new_page(width=400, height=400)
            page.draw_rect(fitz.Rect(72, 184, 216, 256), color=(0, 0, 1), fill=(0.9, 0.9, 1))
            pdf.save(str(pdf_path))
            pdf.close()

            pictures = pipeline.extract_picture_images_with_fitz(
                pdf_path, _FakeDoc(), out_dir, dpi=500, pad_pt=0.0
            )

            self.assertEqual(len(pictures), 1)
            img_path = out_dir / pictures[0]["path"]
            self.assertTrue(img_path.exists())
            with Image.open(img_path) as img:
                # 144pt x 72pt at 500 DPI => 1000 x 500 px
                self.assertAlmostEqual(img.width, 1000, delta=4)
                self.assertAlmostEqual(img.height, 500, delta=4)


if __name__ == "__main__":
    unittest.main()
