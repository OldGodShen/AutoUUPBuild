import base64
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from autouupbuild.ntlite import run_ntlite
from autouupbuild.ntlite_report import ApplyReport, run_with_report


class ReportTests(unittest.TestCase):
    def test_only_completed_items_in_tweaks_section(self):
        report = ApplyReport()
        for line in (
            "映像加载: 完成", "正在应用 - 系统优化", "任务栏 - 小组件: 正在处理",
            "配置 - 视觉效果: 完成", "在鼠标指针下显示阴影: 完成",
            "任务栏 - 结束任务: 完成", "任务栏 - 结束任务: 完成", "任务栏 - 其他: 失败",
            "Windows 更新 - Microsoft Store - 自动安装更新: 完成", r"C:\private: 完成",
            "配置 - 系统优化: 完成", "正在应用 - 电源计划", "整合 - 电源计划: 完成",
            "autounattend.xml: 完成", "配置 - 无人值守: 完成", "保存映像: 完成",
        ):
            report.observe(line)
        self.assertEqual(report.groups, {
            "视觉效果及其他": ["在鼠标指针下显示阴影"],
            "任务栏": ["结束任务"],
            "Windows 更新": ["Microsoft Store - 自动安装更新"],
        })
        self.assertEqual(report.tasks, ["整合 - 电源计划", "配置 - 无人值守", "保存映像"])
        self.assertIn("**3 项**", report.markdown())
        self.assertIn("未识别", ApplyReport().markdown())

    def test_streaming_preserves_logs_exit_code_and_summary(self):
        report = ApplyReport()
        data = "正在应用 - 系统优化\n图形 - 自动 HDR: 完成\n".encode()
        with patch("sys.stdout", new_callable=io.StringIO) as log, tempfile.TemporaryDirectory() as tmp:
            cmd = [sys.executable, "-c", f"import sys; sys.stdout.buffer.write({data!r}); sys.exit(2)"]
            self.assertEqual(run_with_report(cmd, report).returncode, 2)
            self.assertIn(data.decode(), log.getvalue())
            summary = Path(tmp) / "summary"
            summary.write_text("previous\n", encoding="utf-8")
            report.publish(summary)
            self.assertIn("::group::NTLite", log.getvalue())
            self.assertEqual(summary.read_text(encoding="utf-8"), "previous\n" + report.markdown())
            self.assertIn("| 图形 | 1 | 自动 HDR |", report.markdown())


class NTLiteTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cli = self.directory / "NTLCLI.exe"
        self.cli.touch()
        self.xml = b'<Preset xmlns="urn:schemas-nliteos-com:pn.v1"/>'
        self.enterContext(patch.dict(os.environ, {
            "NTLITE_PRESET_B64": base64.b64encode(self.xml).decode(),
            "NTLITE_LICENSE_B64": "",
            "NTLITE_SETTINGS_B64": "",
        }))
        self.run = self.enterContext(patch("autouupbuild.ntlite.subprocess.run"))
        self.check = self.enterContext(patch("autouupbuild.ntlite.check_wim"))

    def test_free_headless_preflight_stops_before_build(self):
        self.run.return_value.returncode = 10
        with self.assertRaisesRegex(RuntimeError, "exit 10"):
            run_ntlite(self.directory)
        self.assertEqual(self.run.call_args.args[0], [self.cli, "/Refresh", "/Exit:WhenDone"])
        self.assertEqual(self.run.call_args.kwargs["stdin"], subprocess.DEVNULL)
        self.check.assert_not_called()

    def test_settings_only_for_preflight_and_apply(self):
        settings = b'<GeneralOptions xmlns="urn:schemas-nliteos-com:pn.v1"><LicenseKey/></GeneralOptions>'
        wim = self.directory / "test.wim"
        wim.write_bytes(b"original")

        def invoke(args, **kwargs):
            self.assertEqual((self.directory / "settings.xml").read_bytes(), settings)
            self.assertFalse((self.directory / "license.dat").exists())
            self.assertNotIn("NTLITE_SETTINGS_B64", os.environ)
            if "/Apply" in args:
                wim.write_bytes(b"changed")
            return subprocess.CompletedProcess(args, 0)

        self.run.side_effect = invoke
        for image in (None, wim):
            with patch.dict(os.environ, {"NTLITE_SETTINGS_B64": base64.b64encode(settings).decode()}):
                run_ntlite(self.directory, image)
            self.assertFalse((self.directory / "settings.xml").exists())

    def test_settings_only_busy_is_not_success(self):
        settings = b'<GeneralOptions xmlns="urn:schemas-nliteos-com:pn.v1"/>'
        os.environ["NTLITE_SETTINGS_B64"] = base64.b64encode(settings).decode()
        self.run.return_value.returncode = 2
        with self.assertRaisesRegex(RuntimeError, "exit 2: .*busy"):
            run_ntlite(self.directory)
        self.assertFalse((self.directory / "settings.xml").exists())

    def test_settings_only_rejects_keys_and_wrong_xml(self):
        for xml in (self.xml, b'<GeneralOptions xmlns="urn:schemas-nliteos-com:pn.v1">'
                              b'<LicenseKey>test</LicenseKey></GeneralOptions>'):
            with patch.dict(os.environ, {"NTLITE_SETTINGS_B64": base64.b64encode(xml).decode()}):
                with self.assertRaises(ValueError):
                    run_ntlite(self.directory)
        self.run.assert_not_called()

    def test_license_alone_rejected(self):
        os.environ["NTLITE_LICENSE_B64"] = base64.b64encode(b"test").decode()
        with self.assertRaisesRegex(ValueError, "requires matching"):
            run_ntlite(self.directory)
        self.run.assert_not_called()

    def test_cleanup_on_unanswered_question(self):
        os.environ["NTLITE_LICENSE_B64"] = base64.b64encode(b"test").decode()
        os.environ["NTLITE_SETTINGS_B64"] = base64.b64encode(b"<Settings/>").decode()
        self.run.return_value.returncode = 9
        with self.assertRaisesRegex(RuntimeError, "exit 9"):
            run_ntlite(self.directory)
        self.assertEqual(list(self.directory.iterdir()), [self.cli])

    def test_apply_requires_a_changed_readable_wim(self):
        wim = self.directory / "test image.wim"
        wim.write_bytes(b"original")

        def apply(args, **kwargs):
            self.assertEqual(args[:3], [self.cli, f"/Source:{wim.resolve()}", "/Index:1"])
            self.assertEqual(Path(args[3].removeprefix("/Preset:")).read_bytes(), self.xml)
            self.assertEqual(args[4:], ["/Apply", "/Save", "/ImageFormat:wim", "/Exit:WhenDone"])
            wim.write_bytes(b"changed")
            return subprocess.CompletedProcess(args, 0)

        self.run.side_effect = apply
        run_ntlite(self.directory, wim)
        self.assertEqual(self.check.call_count, 2)
        self.assertFalse(Path(self.run.call_args.args[0][3].removeprefix("/Preset:")).exists())

    def test_rejects_noop_success(self):
        wim = self.directory / "test.wim"
        wim.touch()
        self.run.return_value.returncode = 0
        with self.assertRaisesRegex(RuntimeError, "did not change"):
            run_ntlite(self.directory, wim)

    @patch("autouupbuild.ntlite.run_with_report")
    def test_no_summary_if_wim_validation_fails(self, runner):
        runner.return_value.returncode = 0
        wim = self.directory / "test.wim"
        wim.touch()
        summary = self.directory / "summary"
        with self.assertRaisesRegex(RuntimeError, "did not change"):
            run_ntlite(self.directory, wim, summary)
        self.assertFalse(summary.exists())

    def test_missing_preset_is_not_a_fallback(self):
        os.environ.pop("NTLITE_PRESET_B64")
        with self.assertRaisesRegex(ValueError, "NTLITE_PRESET_B64"):
            run_ntlite(self.directory)
        self.run.assert_not_called()
