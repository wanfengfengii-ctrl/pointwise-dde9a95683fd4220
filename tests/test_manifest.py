"""运行清单 .pointwise-runtime.json 与工程入口的一致性检查。"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / ".pointwise-runtime.json"


class RuntimeManifestTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))

    def test_manifest_shape(self):
        m = self.manifest
        self.assertEqual(m.get("version"), 1)
        self.assertEqual(m.get("kind"), "web")
        for key in ("setup", "start", "verify", "demo"):
            self.assertIn(key, m, f"清单缺少 {key}")
        # start/verify/demo 各为一条 argv 数组（首元素可执行文件，其余参数）。
        for key in ("start", "verify", "demo"):
            cmd = m[key]
            self.assertIsInstance(cmd, list, f"{key} 必须是参数数组")
            self.assertGreaterEqual(len(cmd), 1)
            self.assertTrue(all(isinstance(a, str) and a for a in cmd),
                            f"{key} 的每个参数都必须是非空字符串")
        # setup 可以是一条 argv，也可以是多条 argv 的数组。
        setup = m["setup"]
        self.assertIsInstance(setup, list)
        self.assertTrue(setup)
        for cmd in setup:
            self.assertIsInstance(cmd, list)
            self.assertTrue(all(isinstance(a, str) for a in cmd))

    def test_referenced_entry_files_exist(self):
        def check_argv(cmd):
            for arg in cmd:
                if arg.endswith(".py"):
                    self.assertTrue((ROOT / arg).exists(),
                                    f"清单引用的脚本不存在: {arg}")
                if arg == "tests":
                    self.assertTrue((ROOT / arg).is_dir())

        check_argv(self.manifest["start"])
        check_argv(self.manifest["verify"])
        check_argv(self.manifest["demo"])
        for cmd in self.manifest["setup"]:
            check_argv(cmd)

    def test_python_sources_compile(self):
        for rel in ["app/db.py", "app/domain.py", "app/webapp.py",
                    "scripts/setup.py", "scripts/demo.py",
                    "tests/test_domain.py", "tests/test_web.py",
                    "tests/test_manifest.py"]:
            path = ROOT / rel
            source = path.read_text(encoding="utf-8")
            compile(source, str(path), "exec")  # 语法错误会抛异常

    def test_verify_command_uses_unittest_discovery(self):
        cmd = self.manifest["verify"]
        self.assertIn("-m", cmd)
        self.assertIn("unittest", cmd)
        self.assertIn("discover", cmd)
        self.assertIn("tests", cmd)


if __name__ == "__main__":
    unittest.main(verbosity=2)
