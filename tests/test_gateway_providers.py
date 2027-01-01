"""Exercise the real ChatOpenAI adapter with offline HTTP responses."""
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import openai

if int(openai.__version__.split(".")[0]) >= 3:
    import httpx2 as httpx
else:
    import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import config_manager
from llm_service import extract_knowledge, generate_chat_stream, get_llm


GATEWAYS = {
    "Cheaper Inference": ("https://api.cheaperinference.com/v1", "gpt-4.1-mini"),
    "FreeAI": ("https://www.freeai.com/api/v1", "auto/chat:free"),
    "MartLLM": ("https://api.martllm.com/v1", "deepseek/deepseek-v4-flash"),
    "AI API (aiapi.network)": ("https://api.aiapi.network/v1", "deepseek-v4.1-flash"),
}


class GatewayTests(unittest.TestCase):
    def test_existing_settings_gain_independent_presets(self):
        self.assertEqual(config_manager.DEFAULT_CONFIG["provider"], "Ollama (Local)")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "app_config.json"
            path.write_text(json.dumps({
                "provider": "Custom Provider",
                "providers": {"Custom Provider": {"api_key": "local", "model_name": "custom"}},
            }))
            with patch.object(config_manager, "CONFIG_FILE", str(path)):
                config = config_manager.load_config()
                self.assertEqual(config["provider"], "Custom Provider")
                providers = config["providers"]
                self.assertEqual(providers["Custom Provider"]["model_name"], "custom")
                for name, (url, model) in GATEWAYS.items():
                    self.assertEqual(providers[name]["base_url"], url)
                    self.assertEqual(providers[name]["model_name"], model)
                    self.assertEqual(providers[name]["api_key"], "")
                providers["FreeAI"]["api_key"] = "fixture"
                config_manager.save_config(config)
                saved = config_manager.load_config()["providers"]
                self.assertEqual(saved["FreeAI"]["api_key"], "fixture")
                self.assertEqual(saved["Cheaper Inference"]["api_key"], "")
                self.assertEqual(saved["Custom Provider"]["api_key"], "local")

    @patch.dict(os.environ, {"OPENAI_API_KEY": "unrelated"})
    def test_no_openai_key_fallback(self):
        for name, (_, model) in GATEWAYS.items():
            for key in (None, "", "  "):
                with self.subTest(name=name, key=key), self.assertRaisesRegex(ValueError, re.escape(name)):
                    get_llm(name, model, api_key=key)

    @patch.dict(os.environ, {
        "OPENAI_CUSTOM_HEADERS": "Authorization: Bearer unrelated\nX-Unrelated: unrelated",
        "OPENAI_ORG_ID": "org-unrelated",
        "OPENAI_ORGANIZATION": "org-unrelated",
        "OPENAI_PROJECT_ID": "proj-unrelated",
    })
    def test_openai_account_headers_stay_out(self):
        for name, (_, model) in GATEWAYS.items():
            with self.subTest(name=name), patch.object(httpx.HTTPTransport, "handle_request") as send:
                chunk = {"object": "chat.completion.chunk", "model": model,
                         "choices": [{"index": 0, "delta": {"role": "assistant", "content": "hi"}}]}
                send.return_value = httpx.Response(
                    200, headers={"content-type": "text/event-stream"},
                    content=f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n",
                )
                options = dict(provider=name, model_name=model, api_key="fixture")
                list(generate_chat_stream([{"role": "user", "content": "hello"}], **options))
                extract_knowledge("Ali", **options)
                self.assertEqual(send.call_count, 2)
                for call in send.call_args_list:
                    headers = call.args[0].headers
                    self.assertEqual(headers["Authorization"], "Bearer fixture")
                    self.assertNotIn("unrelated", str(headers.multi_items()))

    def test_thinking_is_off_only_for_the_known_aiapi_network_models(self):
        ours = "AI API (aiapi.network)"
        cases = [(ours, m, "none") for m in ("deepseek-v4.1-flash", "glm-5.3-flash", "gpt-6.1-terra")]
        cases += [(ours, "another-model", None), ("MartLLM", "deepseek-v4.1-flash", None)]
        for name, model, expected in cases:
            with self.subTest(name=name, model=model), patch.object(httpx.HTTPTransport, "handle_request") as send:
                chunk = {"object": "chat.completion.chunk", "model": model,
                         "choices": [{"index": 0, "delta": {"role": "assistant", "content": "hi"}}]}
                send.return_value = httpx.Response(
                    200, headers={"content-type": "text/event-stream"},
                    content=f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n",
                )
                options = dict(provider=name, model_name=model, api_key="fixture", max_tokens=2048)
                list(generate_chat_stream([{"role": "user", "content": "hello"}], **options))
                body = json.loads(send.call_args.args[0].content)
                self.assertEqual(body.get("reasoning_effort"), expected)

    def test_chat_and_extraction_use_the_same_gateway(self):
        for name, (url, model) in GATEWAYS.items():
            with self.subTest(name=name), patch.object(httpx.HTTPTransport, "handle_request") as send:
                options = dict(provider=name, model_name=model, api_key="fixture",
                               base_url="https://stale.invalid/v1")
                chunk = {"object": "chat.completion.chunk", "model": model,
                         "choices": [{"index": 0, "delta": {"role": "assistant", "content": "hi"}}]}
                send.return_value = httpx.Response(
                    200, headers={"content-type": "text/event-stream"},
                    content=f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n",
                )
                stream = generate_chat_stream([{"role": "user", "content": "hello"}], **options)
                self.assertEqual("".join(part.content for part in stream), "hi")
                graph = {"nodes": [{"id": "a", "label": "ali", "entity_type": "person"}], "edges": []}
                message = {"role": "assistant", "content": json.dumps(graph)}
                send.return_value = httpx.Response(200, json={
                    "id": "fixture", "object": "chat.completion", "created": 1, "model": model,
                    "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
                })
                self.assertEqual(extract_knowledge("Ali", **options).nodes[0].label, "ali")
                self.assertEqual(send.call_count, 2)
                for call in send.call_args_list:
                    request = call.args[0]
                    self.assertEqual(str(request.url), url + "/chat/completions")
                    self.assertEqual(request.headers["Authorization"], "Bearer fixture")
                    self.assertEqual(json.loads(request.content)["model"], model)
                self.assertTrue(json.loads(send.call_args_list[0].args[0].content)["stream"])
                extraction = json.loads(send.call_args_list[1].args[0].content)
                self.assertEqual(extraction["response_format"]["type"], "json_schema")
                self.assertEqual(extraction["temperature"], 0)
