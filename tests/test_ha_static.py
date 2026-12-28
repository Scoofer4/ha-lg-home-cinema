"""Static checks of the Home Assistant part (homeassistant is not needed), and of what the code may use."""

import ast
import json
import re
import unittest

from _util import PKG, ROOT
from roap.device import RoapDevice
from roap.keys import KEYS
from roap.state import EXTERNAL_SOURCES, SOURCES

HA_FILES = ["__init__.py", "config_flow.py", "const.py", "labels.py", "media_player.py"]
ROAP_FILES = sorted(p.name for p in (PKG / "roap").glob("*.py"))

STDLIB_ROAP = {"__future__", "asyncio", "contextlib", "dataclasses", "html", "logging", "re", "struct", "time", "typing", "urllib", "zlib"}
ALLOWED_HA = {"__future__", "collections", "datetime", "ipaddress", "typing", "voluptuous", "homeassistant"}
FORBIDDEN_NAMES = {"eval", "exec", "compile", "__import__", "open", "getattr", "setattr", "breakpoint"}
FORBIDDEN_ATTRS = {"system", "popen", "spawn", "fork", "load", "loads"}


def tree(path):
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def absolute_imports(module):
    names = set()
    for node in ast.walk(module):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            names.add(node.module.split(".")[0])
    return names


def translation(language):
    return json.loads((PKG / "translations" / f"{language}.json").read_text(encoding="utf-8"))


class StaticTest(unittest.TestCase):
    def test_all_python_files_compile(self):
        for path in PKG.rglob("*.py"):
            compile(path.read_text(encoding="utf-8"), str(path), "exec")

    def test_roap_uses_only_stdlib(self):
        for name in ROAP_FILES:
            self.assertLessEqual(absolute_imports(tree(PKG / "roap" / name)), STDLIB_ROAP, name)

    def test_ha_side_imports(self):
        for name in HA_FILES:
            self.assertLessEqual(absolute_imports(tree(PKG / name)), ALLOWED_HA, name)

    def test_no_forbidden_calls(self):
        for path in PKG.rglob("*.py"):
            for node in ast.walk(tree(path)):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                    self.assertNotIn(node.func.id, FORBIDDEN_NAMES, f"{path.name}:{node.lineno}")
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    self.assertNotIn(node.func.attr, FORBIDDEN_ATTRS, f"{path.name}:{node.lineno}")

    def test_manifest(self):
        manifest = json.loads((PKG / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["domain"], "lg_roap")
        self.assertTrue(manifest["config_flow"])
        self.assertEqual(manifest["iot_class"], "local_push")
        self.assertEqual(manifest["requirements"], [])
        self.assertRegex(manifest["version"], r"^\d+\.\d+\.\d+$")

    def test_translations_match(self):
        def keys(obj, prefix=""):
            out = set()
            for key, value in obj.items():
                out.add(prefix + key)
                if isinstance(value, dict):
                    out |= keys(value, prefix + key + ".")
            return out

        cs, en = translation("cs"), translation("en")
        self.assertEqual(keys(cs), keys(en))
        self.assertIn("cannot_connect", cs["config"]["error"])
        self.assertIn("invalid_host", cs["config"]["error"])

    def test_exceptions_are_translated(self):
        messages = translation("en")["exceptions"]
        used = set()
        for name in HA_FILES:
            for node in ast.walk(tree(PKG / name)):
                if isinstance(node, ast.Call):
                    keywords = {k.arg: k.value for k in node.keywords}
                    if "translation_domain" not in keywords:  # not an exception
                        continue
                    key = keywords["translation_key"].value
                    used.add(key)
                    placeholders = {k.value for k in keywords["translation_placeholders"].keys}
                    for language in ("en", "cs"):
                        message = translation(language)["exceptions"][key]["message"]
                        self.assertEqual(set(re.findall(r"{(\w+)}", message)), placeholders, (language, key))
        self.assertEqual(used, set(messages))

    def test_source_options_are_translated(self):
        for language in ("en", "cs"):
            options = translation(language)["selector"]["source"]["options"]
            self.assertEqual(list(options), list(SOURCES), language)

    def test_external_source_options_are_translated(self):
        expected = ["none", *(source for source in SOURCES if source in EXTERNAL_SOURCES)]
        for language in ("en", "cs"):
            texts = translation(language)
            self.assertEqual(list(texts["selector"]["external_source"]["options"]), expected, language)
            self.assertIn("external_source", texts["options"]["step"]["init"]["data"])

    def test_services_yaml_lists_keys_and_sources(self):
        text = (PKG / "services.yaml").read_text(encoding="utf-8")
        options = re.findall(r'^\s+- "([^"]+)"$', text, re.M)
        self.assertEqual(options, list(KEYS) + list(SOURCES))
        self.assertNotIn("INPUT", options)

    def test_media_player_uses_existing_device_api(self):
        used = set()
        for node in ast.walk(tree(PKG / "media_player.py")):
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Attribute)
                and node.value.attr == "_device"
            ):
                used.add(node.attr)
        self.assertTrue(used)
        for name in used:
            self.assertTrue(name == "state" or hasattr(RoapDevice, name), name)

    def test_marketplace_files(self):
        hacs = json.loads((ROOT / "hacs.json").read_text(encoding="utf-8"))
        manifest = json.loads((PKG / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(hacs["name"], manifest["name"])
        for name in ("icon.png", "icon@2x.png", "logo.png", "logo@2x.png"):
            self.assertTrue((PKG / "brand" / name).is_file(), name)

    def test_no_secrets_or_hosts_in_code(self):
        for path in PKG.rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            self.assertNotRegex(text, r"192\.168\.\d+\.\d+", path.name)
            self.assertNotRegex(text.lower(), r"(password|token|secret)\s*=", path.name)


if __name__ == "__main__":
    unittest.main()
