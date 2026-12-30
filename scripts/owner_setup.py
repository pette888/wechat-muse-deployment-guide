"""Private Windows prompts and setup records. Never send their values to the caller's console."""
import json
import os
from pathlib import Path
import runpy

import alpha_setup as alpha
import ble_setup as ble
import windows_setup as win
from windows_setup import Stop, require

FOLDER = Path("outputs/data/muse-setup-private")
PROFILE = "ssh.dpapi"
HINT = "personal-session.dpapi"
TRANSFER = "transfer-attempt.dpapi"


def seal(data, decrypt=False):
    protect = runpy.run_path(str(win.SOURCE / "v6_vault.py"))["protect"]
    return protect(data, decrypt)


def private_dir(root, create=False):
    path = root / FOLDER
    if win.safe(path):
        ble.secure(path)
    elif create:
        ble.secure(path, create=True)
    return path


def read_private(root, name):
    path = private_dir(root) / name
    if not win.safe(path):
        return None
    return seal(win.read(path, 65536), True)


def save_once(root, name, data):
    path = private_dir(root, create=True) / name
    if not win.safe(path):
        win.create(path, seal(data))
    require(read_private(root, name) == data, "binding_changed",
            "已保存的目标与这次选择不一致。请核对原来的主机和收件人，已有绑定未改动。")


def profile(root):
    raw = read_private(root, PROFILE)
    if raw is None:
        return None
    info = json.loads(raw)
    require(type(info) is dict and set(info) == {"server", "port", "key"} and
            (info["key"] is None or type(info["key"]) is str), "profile", "不能确认原 SSH 目标。")
    return info


def store_profile(root, info):
    save_once(root, PROFILE, json.dumps(info, sort_keys=True, ensure_ascii=True).encode())


def check_transfer(root, remote, *, claim=False):
    """A lost SSH reply must never cause a second transfer to an empty destination."""
    expected = dict(server=remote.server, port=remote.port, key=remote.key)
    require(profile(root) == expected, "binding_changed", "未能核实原目标，未传送配对。")
    require(read_private(root, TRANSFER) is None, "transfer_review",
            "此前有迁移尝试，但服务器未找到收发身份。先核实原主机与备份，不自动重复。")
    if claim:
        marker = private_dir(root) / TRANSFER
        win.create(marker, seal(b"reserved-v1"))
        require(read_private(root, TRANSFER) == b"reserved-v1",
                "transfer_review", "无法确认迁移标记，已停止。")


def match_route(lay, sid, apply):
    """Only create an encrypted hint for an unbound installation. Never replace a binding."""
    path = lay.private / "personal.dpapi"
    if win.safe(path):
        data = json.loads(seal(win.read(path, 65536), True))
        require(data["kind"] == path.name and data["value"]["session"].encode("ascii") == sid,
                "binding_changed", "Linux 旁聊和本机现有收件人不一致，未更改任一端。")
        return
    hint = read_private(lay.root, HINT)
    require(hint is None or hint == sid, "binding_changed", "收件提示与当前服务器不一致，未覆盖。")
    if apply and hint is None:
        save_once(lay.root, HINT, sid)


def write_templates(lay):
    src = win.SOURCE.parent / "templates"
    target = private_dir(lay.root, create=True) / "tasks"
    if not win.safe(target):
        target.mkdir()
    require(win.safe(target) and target.is_dir(), "templates", "任务目录异常，未覆盖。")
    for name in ("muse-alerts.txt", "muse-daily.txt"):
        content = win.read(src / name).decode("utf-8-sig").replace("\r\n", "\n")
        require(content.count(win.TEMPLATE) == 1 and content.count("【每轮执行正文】") == 1,
                "templates", "任务模板结构异常，未继续写入。")
        body = content.replace(win.TEMPLATE, str(lay.root)).encode("utf-8")
        output = target / name
        if not win.safe(output):
            win.create(output, body)
        saved = win.read(output)
        # Existing v1.1 drafts differ only in the first-install interval.
        if name == "muse-alerts.txt" and saved == body.replace("每 90 分钟".encode(), "每 10 分钟".encode(), 1):
            continue
        if name == "muse-daily.txt" and saved == body.partition("\n6. 本人记忆".encode())[0] + b"\n":
            continue  # Keep the previous draft. Adding the optional step requires the owner's consent.
        require(saved == body, "templates", "已有个人任务草稿不同，保留原文，请人工核对。", 3)


class Desktop:
    """Nothing here runs during a default or non-interactive check."""
    def __init__(self, interactive):
        self.interactive = interactive
        self._root = None

    def window(self):
        require(self.interactive, "owner", "需要本人在普通 Windows 桌面继续。", 3)
        if self._root is None:
            import tkinter as tk
            self._root = tk.Tk()
            self._root.withdraw()
        return self._root

    def close(self):
        if self._root is not None:
            self._root.destroy()
            self._root = None

    def confirm(self, step, text):
        require(self.interactive, step, "请用 --apply --interactive 在本人设备继续。", 3)
        from tkinter import messagebox
        require(messagebox.askokcancel("微信接入 Muse · 本人确认", text,
                parent=self.window(), default="cancel"), step, "已暂停。重新运行相同入口可继续。", 3)

    def choose_server(self):
        from tkinter import simpledialog, filedialog, messagebox
        parent = self.window()
        address = simpledialog.askstring("选择本人控制的 Linux 服务器",
            "输入 Linux 用户名@主机名，可附加 :端口，默认 22。\n"
            "例如 bridge@example.org:22。只连接这一个目标。\n"
            "请先从服务器控制台核对它的 SSH 指纹。不要在这里填密码。",
            parent=parent)
        require(address, "server", "等待选择可信主机。可直接从相同入口继续。", 3)
        server, colon, port = address.strip().partition(":")
        require(not colon or port.isascii() and port.isdigit() and len(port) <= 5,
                "server", "请使用有效的 SSH 端口。", 2)
        key = None
        if messagebox.askyesno("SSH 登录", "是否从本机选择已有 SSH 私钥文件？\n"
                "选“否”使用 OpenSSH 默认身份。加密密钥须已在本机 SSH 代理中解锁。\n"
                "本机仅加密保存连接目标及文件位置，不复制 SSH 私钥。", parent=parent):
            key = filedialog.askopenfilename(parent=parent, title="选择当前本人账户可用的 SSH 私钥")
            require(key, "key", "已取消私钥选择。", 3)
            key = str(Path(key))
        return dict(server=server, port=int(port) if colon else 22, key=key)

    def alpha_window(self, root, step, message):
        if step == "install":
            dest = root / "tools/alpha" / alpha.ASSET
            self.confirm("alpha_install", "已核验 Alpha 官方安装器。打开安装向导后请本人完成安装并登录微信。")
            alpha.verify(dest)
            os.startfile(str(dest))
        self.confirm("alpha_" + step, message + "\n\n请确认已登录并授权 Alpha，仅在本机启用 HTTP API（5031）和主动推送。"
                     "\n准备好后点击确定复查。")

    def offer_messaging(self):
        from tkinter import messagebox
        return messagebox.askokcancel("仅使用微信收发",
            "没有检测到首次分析配对需要的蓝牙设备。\n"
            "可先只部署微信收发，不读取其他会话。以后可从相同入口补装。\n"
            "点确定仅部署收发，点取消保留原状。", parent=self.window(), default="cancel")

    def show_tasks(self, lay):
        """Local-only handoff. Never paste into an arbitrary chat or mark cloud tasks as installed."""
        import tkinter as tk
        from tkinter import ttk
        dialog = tk.Toplevel(self.window())
        dialog.title("微信接入 Muse · 最后核对两项任务")
        dialog.geometry("760x500")
        ttk.Label(dialog, text="收发和本机分析检查通过。请核实已有任务，避免再建一套。\n"
                  "尚未配置时，将下面两份文字分别交给本人的 Muse 私密管理会话。请勿发到微信收发旁聊。\n"
                  "再核对时间、目标和执行记录，最后在本人微信确认收到。关闭此窗口不会发送消息。",
                  justify="left", padding=12).pack(anchor="w")
        tabs = ttk.Notebook(dialog)
        tabs.pack(fill="both", expand=True, padx=12)
        for title, name in (("定时补查", "muse-alerts.txt"), ("21 点日报", "muse-daily.txt")):
            page = ttk.Frame(tabs)
            tabs.add(page, text=title)
            text = tk.Text(page, wrap="word", width=80, height=12, padx=8, pady=6)
            scroll = ttk.Scrollbar(page, command=text.yview)
            text.configure(yscrollcommand=scroll.set)
            scroll.pack(side="right", fill="y")
            text.pack(fill="both", expand=True)
            text.insert("1.0", win.read(lay.root / FOLDER / "tasks" / name).decode("utf-8"))
            text.configure(state="disabled")
            def select(event, view=text):
                view.tag_add("sel", "1.0", "end-1c")
                return "break"
            text.bind("<Control-a>", select)
        ttk.Button(dialog, text="关闭并保留模板", command=dialog.destroy).pack(side="right", padx=12, pady=10)
        ttk.Label(dialog, text="选中正文后按 Ctrl+A 全选、Ctrl+C 复制。模板包含本机交换路径。",
                  padding=10).pack(side="left")
        dialog.wait_window()
