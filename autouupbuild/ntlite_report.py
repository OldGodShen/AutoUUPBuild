"""Summarize completed NTLCLI tasks without reading the private preset."""

import html
import subprocess
from pathlib import Path


class ApplyReport:
    def __init__(self):
        self.groups = {}
        self.tasks = []
        self.in_tweaks = False

    def observe(self, line):
        line = line.strip()
        if line.startswith("正在应用 - "):
            self.in_tweaks = line == "正在应用 - 系统优化"
        elif line == "配置 - 系统优化: 完成":
            self.in_tweaks = False
        elif line in ("整合 - 电源计划: 完成", "配置 - 无人值守: 完成", "将应答文件复制到映像: 完成",
                      "保存映像: 完成", "重建映像: 完成"):
            task = line.removesuffix(": 完成")
            if task not in self.tasks:
                self.tasks.append(task)
        elif self.in_tweaks and line.endswith(": 完成") and not line.startswith("配置 - "):
            label = line.removesuffix(": 完成")
            if not label or len(label) > 200 or any(char in label for char in "\\/:="):
                return
            group, separator, name = label.partition(" - ")
            if not separator:
                group, name = "视觉效果及其他", label
            items = self.groups.setdefault(group, [])
            if name not in items:
                items.append(name)

    def markdown(self):
        count = sum(len(items) for items in self.groups.values())
        lines = ["## NTLite 配置明细（独立 WIM）", ""]
        if count:
            lines += [
                f"NTLCLI 报告完成 **{count} 项**调整。以下是配置名称，不代表开关状态或安装后验证结果。",
                "", "| 分类 | 数量 | 已完成的配置 |", "| --- | ---: | --- |",
            ]
            for group, items in self.groups.items():
                lines.append(f"| {escape(group)} | {len(items)} | {'、'.join(map(escape, items))} |")
        else:
            lines.append("未识别到逐项完成记录，请查看 NTLCLI 原始日志。")
        if self.tasks:
            lines += ["", "**其他已完成任务：** " + "、".join(self.tasks)]
        return "\n".join(lines) + "\n"

    def publish(self, summary):
        markdown = self.markdown()
        print("::group::NTLite 配置明细")
        print(markdown)
        print("::endgroup::")
        with Path(summary).open("a", encoding="utf-8") as output:
            output.write(markdown)


def escape(text):
    return html.escape(text).replace("|", "&#124;").replace("[", "&#91;").replace("]", "&#93;")


def run_with_report(command, report, **kwargs):
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **kwargs) as proc:
        for raw in proc.stdout:
            line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
            print(line, flush=True)
            report.observe(line)
        code = proc.wait()
    return subprocess.CompletedProcess(command, code)
