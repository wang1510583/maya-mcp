"""Maya 2024 companion panel for the selected Motion Studio library."""

import json
from pathlib import Path

from PySide2 import QtCore as Q, QtGui, QtNetwork, QtWidgets as W
import maya.cmds as c
from maya.OpenMaya import MFileIO
import maya.api.OpenMaya as om

from . import motion_library as ml, studio_client as client, studio_solve as solve

from .studio_transfer import Receiver

_WINDOW = None


def show(parent=None):
    global _WINDOW
    if parent is None:
        from maya import OpenMayaUI
        import shiboken2

        parent = shiboken2.wrapInstance(int(OpenMayaUI.MQtUtil.mainWindow()), W.QWidget)
    if _WINDOW is None:
        _WINDOW = Panel(parent)
    _WINDOW.showNormal()
    _WINDOW.raise_()
    _WINDOW.run(_WINDOW.refresh)
    return _WINDOW


def label(row):
    return "FBX · A1" if row.get("fbx") else "控制器"


def summary(row):
    return "{}  ·  {:g} fps  ·  {:g}–{:g} 帧  ·  {:.2f} 秒".format(
        label(row),
        row["fps"],
        row["start"],
        row["start"] + row["frames"],
        row["duration"],
    )


class ConnectionDialog(W.QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("动序 · 连接设置")
        self.setMinimumWidth(460)
        is_remote = client.current and client.current.url
        self.previous = client.current if is_remote else client.settings.remembered()
        form = W.QFormLayout(self)
        form.setContentsMargins(18, 18, 18, 18)
        form.setSpacing(12)
        self.mode = W.QComboBox()
        self.mode.addItems(["本机动作库", "远程动作库"])
        self.address = W.QLineEdit()
        self.address.setPlaceholderText("例如 100.100.100.10:8787 或 https://域名")
        self.secret = W.QLineEdit()
        self.secret.setEchoMode(W.QLineEdit.Password)
        self.secret.setMaxLength(256)
        if self.previous and self.previous.url:
            self.address.setText(self.previous.url)
        if is_remote:
            self.mode.setCurrentIndex(1)
        form.addRow("连接方式", self.mode)
        form.addRow("服务器地址", self.address)
        form.addRow("访问密钥", self.secret)
        self.hint = W.QLabel()
        self.hint.setWordWrap(True)
        self.hint.setTextFormat(Q.Qt.PlainText)
        form.addRow(self.hint)
        self.message = W.QLabel()
        self.message.setTextFormat(Q.Qt.PlainText)
        self.message.setWordWrap(True)
        form.addRow(self.message)
        buttons = W.QHBoxLayout()
        test = W.QPushButton("测试连接")
        cancel = W.QPushButton("取消")
        save = W.QPushButton("保存并连接")
        save.setObjectName("action")
        save.setDefault(True)
        buttons.addWidget(test)
        buttons.addStretch()
        buttons.addWidget(cancel)
        buttons.addWidget(save)
        form.addRow(buttons)
        test.clicked.connect(lambda: self.check(False))
        cancel.clicked.connect(self.reject)
        save.clicked.connect(lambda: self.check(True))
        self.mode.currentIndexChanged.connect(self.update_form)
        self.address.textChanged.connect(self.secret.clear)
        self.address.textChanged.connect(self.update_form)
        self.secret.textChanged.connect(self.update_form)
        self.update_form()

    def reusable_key(self):
        return self.previous and self.previous.url and self.address.text().strip() == self.previous.url

    def update_form(self, *_):
        self.message.clear()
        remote = self.mode.currentIndex() == 1
        self.address.setEnabled(remote)
        self.secret.setEnabled(remote)
        self.secret.setPlaceholderText("留空沿用已保存的密钥" if self.reusable_key() else "输入服务器访问密钥")
        self.hint.setText(
            "请先连接 Tailscale，或使用 HTTPS 地址。密钥将由当前 Windows 用户加密保存。"
            "浏览器首次打开时需单独登录。"
            if remote else
            "连接时会尝试启动本机动作库。上次验证的远程地址和密钥会保留，方便下次切换。"
        )

    def check(self, save):
        try:
            if self.mode.currentIndex() == 1:
                address = client.settings.normalize(self.address.text())
                secret = self.secret.text().strip()
                if not secret and self.reusable_key():
                    secret = self.previous.secret
                target = client.settings.Connection(address, secret)
            else:
                target = client.settings.Connection()
            self.message.setText("正在连接…")
            self.message.repaint()
            if save:
                client.configure(target)
                self.accept()
            else:
                if not target.url:
                    client.connect(target)
                info = client.probe(target)
                self.message.setText("连接成功 · 动序 " + info["version"])
        except Exception as exc:
            self.message.setText("未连接 · " + str(exc))


class Panel(W.QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("MotionStudioMaya")
        self.setWindowTitle("动序  ·  Maya 动作库")
        self.setWindowFlags(self.windowFlags() | Q.Qt.WindowMinMaxButtonsHint)
        self.resize(
            710, min(764, max(580, self.screen().availableGeometry().height() - 110))
        )
        self.busy = False
        self.rows = []
        self.last = ""
        self.network = QtNetwork.QNetworkAccessManager(self)
        self.pending = False
        self.receiver = Receiver()
        self.verified = False
        self.timer = Q.QTimer(self)
        self.timer.setInterval(1100)
        self.timer.timeout.connect(self.poll)
        self.setStyleSheet("""
            QDialog#MotionStudioMaya {background:#272d34;color:#dce6ee}
            #MotionStudioMaya QLabel {color:#d5e0e8}
            #MotionStudioMaya QLineEdit, #MotionStudioMaya QComboBox {
                border:1px solid #495560;background:#1d2229;border-radius:4px;padding:5px}
            #MotionStudioMaya QPushButton {background:#36414c;color:#e2ebf2;border-radius:4px;
                padding:7px 12px;border:1px solid #4c5865}
            #MotionStudioMaya QPushButton:hover {background:#475563}
            #MotionStudioMaya QPushButton:disabled {color:#8b939a;background:#303840}
            #MotionStudioMaya QPushButton#action:enabled {background:#60d9c2;color:#102924;
                font-weight:bold;border:1px solid #60d9c2}
            #MotionStudioMaya QPushButton#action:hover {background:#8debd7}
            #MotionStudioMaya QTreeWidget {background:#1d232b;border:1px solid #424d59;
                border-radius:4px;alternate-background-color:#222931;outline:0}
            #MotionStudioMaya QTreeWidget::item {padding:6px 1px}
            #MotionStudioMaya QTreeWidget::item:selected {background:#235048;color:#e6fffa}
            #MotionStudioMaya QHeaderView::section {padding:5px;border:0;background:#34404b}
            #MotionStudioMaya QCheckBox {color:#d5e0e8}
        """)
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        def row():
            line = W.QHBoxLayout()
            layout.addLayout(line)
            return line

        def button(line, name, fn, tip):
            b = W.QPushButton(name)
            b.setToolTip(tip)
            b.setAutoDefault(False)
            b.clicked.connect(lambda: self.run(fn))
            line.addWidget(b)
            return b

        header = row()
        header.addWidget(
            W.QLabel('<b style="color:#65e3c8;font-size:17px">动序</b>　MOTION STUDIO')
        )
        header.addStretch()
        self.badge = W.QLabel("正在连接")
        header.addWidget(self.badge)
        button(header, "连接设置", self.configure, "选择本机或远程动作库，测试服务器连接")
        button(header, "打开网页", self.web, "在默认浏览器打开动序")
        button(header, "刷新", self.refresh, "重新连接并刷新场景角色和动作")
        line = row()
        line.addWidget(W.QLabel("目标角色"))
        self.rigs = W.QComboBox()
        self.rigs.currentIndexChanged.connect(self.details)
        line.addWidget(self.rigs, 1)
        self.people = W.QCheckBox("仅人物")
        self.people.setToolTip("勾选后，导入和导出都跳过通用部件，保留道具和外部连接。")
        self.people.setChecked(True)
        line.addWidget(self.people)
        self.restore = button(
            line, "恢复标准 A Pose", self.restore_pose,
            "将目标角色恢复到系统 A Pose，保留普通控制器位移与模式。无需连接动作库。",
        )
        line = row()
        self.search = W.QLineEdit()
        self.search.setPlaceholderText("搜索动作名称、文件名或标签")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.filter)
        line.addWidget(self.search, 1)
        self.category = W.QComboBox()
        self.category.currentIndexChanged.connect(self.filter)
        line.addWidget(self.category)
        self.kind = W.QComboBox()
        self.kind.addItems(["全部类型", "控制器", "FBX · A1"])
        self.kind.currentIndexChanged.connect(self.filter)
        line.addWidget(self.kind)
        self.table = W.QTreeWidget()
        self.table.setRootIsDecorated(False)
        self.table.setAlternatingRowColors(True)
        self.table.setHeaderLabels(["动作名称", "类型", "帧率", "时长", "切换"])
        self.table.setSelectionMode(W.QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(W.QAbstractItemView.NoEditTriggers)
        self.table.header().setStretchLastSection(False)
        for i, n in enumerate([220, 85, 70, 78, 58]):
            self.table.setColumnWidth(i, n)
        self.table.header().setSectionResizeMode(0, W.QHeaderView.Stretch)
        self.table.currentItemChanged.connect(self.details)
        self.table.itemDoubleClicked.connect(lambda: self.run(self.apply))
        layout.addWidget(self.table, 1)
        self.info = W.QLabel()
        self.info.setTextFormat(Q.Qt.PlainText)
        self.info.setWordWrap(True)
        self.info.setMinimumHeight(42)
        layout.addWidget(self.info)
        line = row()
        self.ground = W.QCheckBox("保持脚部 IK 落地和手部撑地")
        self.ground.setChecked(True)
        line.addWidget(self.ground)
        self.current = W.QCheckBox("FBX 从当前帧开始")
        self.current.setChecked(False)
        line.addWidget(self.current)
        line.addStretch()
        self.standalone = button(
            line,
            "独立标准骨架",
            self.skeleton,
            "新建独立的 A1 关节组，保留场景中的原有绑定",
        )
        line = row()
        button(line, "添加文件…", self.add_file, "把本机 .fbx 或 .rigmotion 加入网页库")
        self.advanced = W.QPushButton("高级设置")
        self.advanced.setAutoDefault(False)
        self.advanced.setToolTip("查看或切换参考姿态，选择脊柱和颈部辅助控制器")
        self.pose_menu = W.QMenu(self.advanced)
        self.pose_menu.aboutToShow.connect(self.pose_options)
        self.advanced.setMenu(self.pose_menu)
        line.addWidget(self.advanced)
        line.addStretch()
        self.save = button(
            line,
            "导出到动作库…",
            self.publish,
            "导出完整控制器曲线和模式键，直接加入网页库",
        )
        self.load = button(
            line, "导入到控制器", self.apply, "把所选动作导入到目标绑定，可整体撤销"
        )
        self.load.setObjectName("action")
        self.status = W.QLabel("网页「导出到 Maya」可直接导入。右键「发送到 Maya」可在这里选中动作。")
        self.status.setTextFormat(Q.Qt.PlainText)
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(Q.Qt.TextSelectableByMouse)
        layout.addWidget(self.status)
        self.details()

    def showEvent(self, event):
        super().showEvent(event)
        self.timer.start()
        Q.QTimer.singleShot(0, self.poll)

    def hideEvent(self, event):
        if self.isMinimized() or event.spontaneous():
            return super().hideEvent(event)
        self.timer.stop()
        if not self.busy:
            self.retire()
        super().hideEvent(event)

    def retire(self):
        # Use the previous origin for the last request. Pending replies
        # capture this receiver and cannot be accepted by the new one.
        if self.verified:
            reply = self.request("bye", {"client": self.receiver.key})
            reply.finished.connect(reply.deleteLater)
        self.pending = False
        self.receiver = Receiver()
        self.verified = False

    def configure(self):
        if ConnectionDialog(self).exec_() != W.QDialog.Accepted:
            return
        self.retire()
        self.last = ""
        self.rows = []
        self.table.clear()
        self.search.clear()
        self.kind.setCurrentIndex(0)
        self.category.setCurrentIndex(0)
        self.refresh()
        if self.rigs.count():
            self.status.setText("已切换到" + ("远程动作库" if client.active().url else "本机动作库") + "。")

    def run(self, fn):
        if self.busy:
            return
        self.busy = True
        try:
            return fn()
        except Exception as ex:
            self.status.setText("未完成 · " + str(ex))
            c.warning("动序 · " + str(ex))
        finally:
            self.busy = False

    def web(self):
        QtGui.QDesktopServices.openUrl(Q.QUrl(client.connect()))

    def request(self, route, body):
        target = self.receiver.server
        req = QtNetwork.QNetworkRequest(Q.QUrl(client.base_url(target) + "/api/maya/" + route))
        req.setAttribute(QtNetwork.QNetworkRequest.RedirectPolicyAttribute,
                         QtNetwork.QNetworkRequest.ManualRedirectPolicy)
        for key, value in target.headers().items():
            req.setRawHeader(key.encode("ascii"), value.encode("ascii"))
        req.setRawHeader(b"Content-Type", b"application/json")
        self.network.setProxy(QtNetwork.QNetworkProxy(QtNetwork.QNetworkProxy.NoProxy))
        reply = self.network.post(req, json.dumps(body).encode())
        timer = Q.QTimer(reply)
        timer.setSingleShot(True)
        timer.timeout.connect(reply.abort)
        timer.start(4000 if target.url else 2400)
        return reply

    def poll(self):
        if self.pending or self.busy or not self.isVisible():
            return
        if MFileIO.isReadingFile() or MFileIO.isNewingFile() or MFileIO.isWritingFile():
            return
        busy = c.play(q=True, state=True) or bool(W.QApplication.activeModalWidget())
        if not busy and not self.rigs.view().isVisible():
            self.sync_rigs()
        if not self.verified:
            return
        receiver = self.receiver
        if receiver.server is not client.current:
            self.badge.setText("连接已改变 · 请刷新")
            return
        if receiver.report:
            try:
                receiver.finish()
            except ValueError:
                receiver.report = None  # Service restarted or result already accepted.
            except Exception:
                return
        payload = receiver.heartbeat(self.rigs.currentText(), busy)
        reply = self.request("heartbeat", payload)
        self.pending = True

        def complete():
            reply.deleteLater()
            if receiver is not self.receiver:
                return
            self.pending = False
            if receiver.server is not client.current or self.busy or not self.isVisible():
                return
            if reply.error() != QtNetwork.QNetworkReply.NoError:
                self.badge.setText("未连接 · 请刷新")
                return
            if (busy or W.QApplication.activeModalWidget() or c.play(q=True, state=True)
                    or MFileIO.isReadingFile() or MFileIO.isNewingFile() or MFileIO.isWritingFile()):
                return
            try:
                message = json.loads(bytes(reply.readAll()))
                self.badge.setText(self.online_text)
                if message.get("job"):
                    self.run(lambda: self.import_export(message["job"]))
                else:
                    self.receive(message.get("selection", {}))
            except Exception as ex:
                self.status.setText(str(ex))

        reply.finished.connect(complete)

    def import_export(self, job):
        subject = "角色 FBX" if job["kind"] == "character" else "动作"
        self.status.setText("正在接收网页" + subject + "「" + job["name"] + "」…")
        root, message = self.receiver.run(
            job, self.generate, self.people.isChecked(), self.ground.isChecked()
        )
        self.sync_rigs()
        if root:
            self.rigs.setCurrentText(root)
        self.status.setText(message)

    def receive(self, event):
        if event.get("token") and event["token"] != self.last:
            key = client.identifier(event["id"])
            self.refresh(key)
            self.last = event["token"]
            if self.selected() and self.selected()["id"] == key:
                self.status.setText(
                    "网页已发送「"
                    + self.selected()["name"]
                    + "」。请确认目标角色，再点击导入。"
                )
                self.raise_()

    def selected(self):
        item = self.table.currentItem()
        return item.data(0, Q.Qt.UserRole) if item else None

    def refresh(self, key=None):
        # Local pose tools remain available if the catalog cannot be reached.
        self.sync_rigs()
        if self.receiver.server is not client.current:
            self.retire()
        self.badge.setText("连接中…")
        try:
            catalog = client.catalog()
        except Exception:
            self.verified = False
            self.badge.setText("未连接 · 请刷新")
            raise
        self.rows = sorted(
            (r for r in catalog["motions"] if not r.get("archived")),
            key=lambda x: x.get("created", 0),
            reverse=True,
        )
        previous = self.category.currentText()
        self.category.blockSignals(True)
        self.category.clear()
        self.category.addItems(["全部分类", "我的收藏"] + catalog["categories"])
        if not key:
            self.category.setCurrentText(previous)
        self.category.blockSignals(False)
        if key:
            self.kind.setCurrentIndex(0)
            self.search.clear()
        self.filter()
        if key:
            for i in range(self.table.topLevelItemCount()):
                item = self.table.topLevelItem(i)
                if item.data(0, Q.Qt.UserRole)["id"] == key:
                    self.table.setCurrentItem(item)
                    self.table.scrollToItem(item)
                    break
        self.online_text = ("远程在线" if client.active().url else "本机在线") + "  ·  " + catalog["version"]
        self.badge.setText(self.online_text)
        self.badge.setToolTip(client.base_url())
        self.verified = True
        self.details()
        if not self.rigs.count():
            self.status.setText("可从网页直接导入角色 FBX。导入动作需要先创建或打开集成绑定。")

    def sync_rigs(self):
        roots = ml.roots()
        if roots == [self.rigs.itemText(i) for i in range(self.rigs.count())]:
            return
        old = self.rigs.currentText()
        self.rigs.clear()
        self.rigs.addItems(roots)
        if old in roots:
            self.rigs.setCurrentText(old)
        elif not roots:
            self.status.setText("可从网页直接导入角色 FBX。导入动作需要先创建或打开集成绑定。")
        elif len(roots) > 1:
            self.rigs.setCurrentIndex(-1)
            self.status.setText("检测到多个绑定，请选择目标角色。")
        else:
            self.status.setText("已检测到集成绑定，导入前请确认目标角色。")
        self.details()

    def filter(self, *_):
        prev = (self.selected() or {}).get("id")
        self.table.clear()
        query = self.search.text().strip().casefold()
        cat = self.category.currentText()
        match = None
        for row in self.rows:
            if self.category.currentIndex() == 1 and not row.get("favorite"):
                continue
            if self.category.currentIndex() > 1 and not (
                row["category"] == cat or row["category"].startswith(cat + " / ")
            ):
                continue
            if self.kind.currentIndex() > 0 and self.kind.currentText() != label(row):
                continue
            if (
                query
                not in " ".join(
                    [row["name"], row["original"]] + row.get("tags", [])
                ).casefold()
            ):
                continue
            item = W.QTreeWidgetItem(
                [
                    row["name"],
                    label(row),
                    "{:g}".format(row["fps"]),
                    "{:.2f} 秒".format(row["duration"]),
                    str(len(row["events"])) if not row.get("fbx") else "—",
                ]
            )
            item.setData(0, Q.Qt.UserRole, row)
            item.setToolTip(0, row["original"] + " · " + row["category"])
            item.setForeground(
                1,
                QtGui.QBrush(QtGui.QColor("#66dac4" if row.get("fbx") else "#98bde9")),
            )
            self.table.addTopLevelItem(item)
            if prev == row["id"]:
                match = item
        if self.table.topLevelItemCount():
            self.table.setCurrentItem(match or self.table.topLevelItem(0))
        self.details()

    def details(self, *_):
        row = self.selected()
        rig = bool(self.rigs.currentText())
        fbx = bool(row and row.get("fbx"))
        self.load.setEnabled(rig and bool(row))
        self.save.setEnabled(rig)
        self.standalone.setEnabled(fbx)
        self.current.setEnabled(fbx)
        self.people.setEnabled(rig)
        self.restore.setEnabled(rig)
        self.advanced.setEnabled(rig)
        self.ground.setEnabled(not fbx)
        if not row:
            self.info.setText("未找到动作。可清空筛选条件，或从 Maya 导出到库。")
            return
        detail = "{} 条曲线 · {} 个键 · {} 次切换".format(
            row["curves"], row["keys"], len(row["events"])
        )
        if fbx:
            detail = (
                "按源关键时刻求解控制器。使用手臂 FK 和腿部 IK，也可单独导入标准骨架。"
            )
        self.info.setText(summary(row) + "\n" + detail)

    def root(self):
        value = self.rigs.currentText()
        if value not in ml.roots():
            raise ValueError("请刷新并选择当前场景的集成角色绑定。")
        return value

    def require(self):
        row = self.selected()
        if not row:
            raise ValueError("请先选择动作。")
        return row

    def start(self, row):
        if self.current.isChecked():
            return c.currentTime(q=True)
        fps = om.MTime(1, om.MTime.kSeconds).asUnits(om.MTime.uiUnit())
        return row["start"] * fps / row["fps"]

    def restore_pose(self):
        root = self.root()
        frame = c.currentTime(q=True)
        text = (
            "将 {} 在第 {:g} 帧恢复到系统 A Pose？\n"
            "保留普通控制器的位移和模式，调整旋转及 IK 位置。\n"
            "已有动画的通道只在当前帧写键，未打键的通道会更改静态值。可按 Ctrl+Z 撤销。"
        ).format(root, frame)
        if ml.standard_pose.manual(root):
            text += "\n本次会启用系统参考，原手动参考仍可在高级设置中切换。"
        if not self.confirm(text, "恢复标准 A Pose"):
            return
        if root != self.root() or frame != c.currentTime(q=True):
            raise ValueError("目标角色或当前帧已变化，请重新确认。")
        count, keyed = ml.standard_pose.restore(root)
        self.status.setText(
            "已恢复标准 A Pose · 调整 {} 条通道 · 当前帧写入 {} 个键 · Ctrl+Z 可撤销".format(count, keyed)
            if count else "角色已处于标准 A Pose。"
        )

    def pose_options(self):
        menu = self.pose_menu
        menu.clear()
        self.run(self.populate_pose_options)

    def populate_pose_options(self):
        root = self.root()
        system = bool(ml.standard_pose.read(root)) and not ml.standard_pose.manual(root)
        label = "系统 A Pose" if system else "手动姿态" if ml.standard_pose.manual(root) else "绑定零位"
        menu = self.pose_menu
        menu.addAction("当前参考 · " + label).setEnabled(False)

        def action(text, fn):
            def invoke():
                if self.root() != root:
                    raise ValueError("目标角色已变化，请重新选择。")
                fn(root)
            menu.addAction(text).triggered.connect(lambda: self.run(invoke))

        if not system or c.objExists(root + "." + ml.PROFILE):
            action("改用手动参考" if system else "启用系统参考", self.toggle_reference)
        action("记录参考姿态…", self.calibrate)
        if ml.adapt.existing(root).get("helpers"):
            menu.addSeparator()
            action("选择脊柱和颈部辅助控制器", ml.adapt.select_helpers)

    def toggle_reference(self, root):
        system = ml.standard_pose.manual(root) or not ml.standard_pose.read(root)
        ml.select_reference(root, system)
        self.status.setText("已切换参考，当前姿态和关键帧保持不变。保存场景后保留设置。")

    def calibrate(self, root):
        text = ("为 {} 记录当前旋转作为动作参考姿态？\n请先将各模式切到 0。"
                "这会替换原手动参考，不会修改关键帧或蒙皮。").format(root)
        if self.confirm(text, "记录参考姿态") and root == self.root():
            count = ml.calibrate(root)
            self.status.setText("已记录 {} 条旋转通道，保存场景后保留。".format(count))

    def confirm(self, text, title="确认导入"):
        return (
            W.QMessageBox.question(
                self,
                "动序 · " + title,
                text,
                W.QMessageBox.Yes | W.QMessageBox.No,
                W.QMessageBox.No,
            )
            == W.QMessageBox.Yes
        )

    def publish(self):
        root = self.root()
        name, ok = W.QInputDialog.getText(
            self,
            "导出到动序",
            "动作名称",
            W.QLineEdit.Normal,
            Path(c.file(q=True, sn=True)).stem,
        )
        if not ok:
            return
        if any(row["name"].casefold() == name.strip().casefold() for row in self.rows):
            if not self.confirm(
                "库里有同名动作。是否保留原动作并另存新版本？相同内容会复用已有条目。"
            ):
                return
        result = client.send_native(root, name, self.people.isChecked())
        self.added(result)

    def added(self, result):
        self.refresh(result["id"])
        shown = self.selected()
        if not shown or result["id"] != shown["id"]:
            self.status.setText("相同内容已在回收站中，请在网页恢复。")
        elif result.get("warning"):
            self.status.setText(result["warning"])
        else:
            self.status.setText(
                ("已导出到动作库 · " if result["added"] else "相同动作已存在 · ")
                + shown["name"]
            )

    def add_file(self):
        path, _ = W.QFileDialog.getOpenFileName(
            self, "添加到动序动作库", "", "动作文件 (*.rigmotion *.fbx *.FBX)"
        )
        if not path:
            return
        source = Path(path)
        if source.stat().st_size > client.LIMIT:
            raise ValueError("文件超过 64 MB。")
        self.added(client.upload(source.read_bytes(), source.name))

    def generate(self, fn):
        box = W.QProgressDialog("从标准骨架计算动作…", "取消", 0, 100, self)
        box.setWindowTitle("动序")
        box.setWindowModality(Q.Qt.ApplicationModal)
        box.setAutoClose(False)
        box.setMinimumDuration(0)
        box.show()

        def advance(i, n):
            box.setValue(round(100 * i / n))
            if box.wasCanceled():
                raise ValueError("已取消导入，保留原场景。")

        try:
            return fn(advance)
        finally:
            box.close()
            box.deleteLater()

    def skeleton(self):
        row = self.require()
        if not row.get("fbx"):
            raise ValueError("请先选择 FBX。")
        start = self.start(row)
        change = self.generate(lambda cb: solve.skeleton(row, start, cb))
        self.status.setText(
            "已新建 "
            + change["group"]
            + "，从第 {:g} 帧开始。Ctrl+Z 可撤销。".format(start)
        )

    def apply(self):
        row, root = self.require(), self.root()
        people = self.people.isChecked()
        if row.get("fbx"):
            job = solve.plan(root, row)
            count = len(job[3])
            start = self.start(row)
            explanation = (
                "将按源动作的 {} 个关键时刻生成可编辑控制器键，从第 {:g} 帧开始。"
                "保留通用部件，身体和手臂使用默认模式，脚部使用 IK。"
                "FBX 不含原生模式切换，肢段扭转由目标绑定求解。"
            ).format(len(row["times"]), start)
            if job[4]["studioNotes"]:
                explanation += "\n" + "\n".join(job[4]["studioNotes"])
        else:
            clip, count, notes = client.native(root, row, people)
            explanation = (
                "源动作含 " + ml.describe(clip)
                + "。"
                + ("保留通用部件。" if people else "通用部件按编号匹配。")
            )
            if notes:
                explanation += "\n" + "\n".join(notes)
        message = (
            "将「{}」导入 {}？\n{}\n\n将替换对应通道的整条曲线（共 {} 条）及静态值，保留播放范围。"
            "可用 Ctrl+Z 整体撤销。"
        ).format(row["name"], root, explanation, count)
        if not self.confirm(message):
            return
        if root != self.root():
            raise ValueError("目标角色已变化，请重新选择。")
        if row.get("fbx"):
            result = self.generate(lambda cb: solve.apply(root, row, start, cb))
        else:
            result = ml.apply(root, clip, self.ground.isChecked(), people)
        self.status.setText(
            "已导入「{}」 · {} 条曲线".format(row["name"], result["curves"])
            + (" · 跳过 {} 个通道".format(result["skipped"]) if result.get("skipped") else "")
            + " · Ctrl+Z 可撤销"
        )
