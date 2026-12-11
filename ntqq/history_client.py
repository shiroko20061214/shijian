"""Read a selected history page from a user's already configured local OneBot endpoint."""
import http.client
import json
import sqlite3
from contextlib import closing

LABEL = {"text":"文本","image":"图片","record":"语音","video":"视频","file":"文件","face":"表情",
         "reply":"引用","forward":"合并转发","at":"提及","json":"卡片","xml":"卡片"}


class HistoryClient:
    timeout = 20

    def __init__(self, port, token):
        self.port = int(port)
        if not 1 <= self.port <= 65535:
            raise ValueError("端口应在 1–65535 之间。")
        if "\r" in token or "\n" in token:
            raise ValueError("访问令牌格式有误。")
        self.token = token
        self.chats = {}
        self.account = ""
        self.history_note = ""
        self._root_actions = False
        self._listed_account = None

    def identity(self):
        data = self._call("get_login_info")
        account = str((data or {}).get("user_id") or "")
        if not account.isdecimal() or int(account) <= 0:
            raise ValueError("接口尚未登录 QQ，请登录后重试。")
        self.account = account
        return account

    def _call(self, action, **params):
        status, blob = self._request(action, params, self._root_actions)
        if action == "get_login_info" and not self._root_actions and status in (404,405):
            status, blob = self._request(action, params, True)
            if status == 200:
                self._root_actions = True
        if status != 200:
            raise ValueError(f"本机接口返回 HTTP {status}，请核对端口、访问令牌和接口权限。")
        try:
            obj = json.loads(blob)
        except (UnicodeError, ValueError) as e:
            raise ValueError("服务未返回 OneBot JSON 响应，请核对 HTTP 端口。") from e
        if not isinstance(obj, dict) or obj.get("status") != "ok" or obj.get("retcode", 0) != 0:
            raise ValueError(action + " 调用失败，请确认协议端支持此接口并已登录。")
        return obj.get("data")

    def _timeout(self, action):
        return self.timeout

    def _request(self, action, params, envelope):
        client = http.client.HTTPConnection("127.0.0.1", self.port, timeout=self._timeout(action))
        try:
            headers = {"Content-Type":"application/json"}
            if self.token:
                headers["Authorization"] = "Bearer " + self.token
            body = {"action":action,"params":params} if envelope else params
            client.request("POST", "/" if envelope else "/" + action, json.dumps(body).encode(), headers)
            res = client.getresponse()
            blob = res.read((32 << 20) + 1)
            if len(blob) > 32 << 20:
                raise ValueError("接口响应超过 32 MiB，请减少读取条数。")
            return res.status, blob
        except (OSError, http.client.HTTPException) as e:
            raise ValueError("无法连接本机 OneBot HTTP 服务，请核对端口与运行状态。") from e
        finally:
            client.close()

    def connect(self):
        account = self.identity()
        self.chats.clear()
        for action, kind, id_col in (("get_group_list","group","group_id"),("get_friend_list","private","user_id")):
            for item in self._call(action):
                peer = str(item[id_col])
                title = item.get("group_name") or item.get("remark") or item.get("nickname") or peer
                self.chats[kind + ":" + peer] = {"kind":kind,"peer":peer,"title":title}
        self._listed_account = account
        return {"account":account, "chats":list(self.chats.values())}

    def history(self, conv, limit, sequence, continuous=False, stop=lambda: None):
        target = self.chats[conv]
        count = int(limit)
        if not (2 if continuous else 1) <= count <= 100:
            raise ValueError("单批可读取 1–100 条，连续分页每批至少 2 条。")
        anchor = int(sequence or 0)
        group = target["kind"] == "group"
        action = "get_group_msg_history" if group else "get_friend_msg_history"
        if self.identity() != self._listed_account:
            raise ValueError("接口账号已切换，请重新获取会话列表。")
        self.history_note = ""
        # An unnamed temporary SQLite database keeps deduplication bounded in memory.
        with closing(sqlite3.connect("")) as seen:
            seen.execute("CREATE TABLE seen(k TEXT PRIMARY KEY) WITHOUT ROWID")
            msgid = anchor
            while True:
                stop()
                args = {"group_id" if group else "user_id":int(target["peer"]), "message_seq":str(anchor),
                        "message_id":msgid, "count":count,"reverse_order":True}
                data = self._call(action, **args)
                if not isinstance(data, dict) or not isinstance(data.get("messages"),list):
                    raise ValueError("此协议端未返回支持的历史消息列表。")
                batch = data["messages"]
                if not batch:
                    self.history_note = "接口已返回空页。"
                    break
                new = 0
                for m in batch:
                    stop()
                    ident = m.get("message_id")
                    if continuous and ident is None:
                        raise ValueError("此接口缺少分页去重所需的消息 ID，请改为读取一批。")
                    if ident is not None and not seen.execute("INSERT OR IGNORE INTO seen VALUES(?)",(str(ident),)).rowcount:
                        continue
                    new += 1
                    yield self._record(target, m)
                if not continuous:
                    self.history_note = "已读取指定的一批消息。"
                    break
                oldest = min(batch, key=lambda m:(int(m.get("time") or 0),int(m.get("message_seq") or 0)))
                next_id = int(oldest["message_id"])
                next_seq = int(oldest.get("message_seq") or next_id)
                if not new or (msgid,anchor) == (next_id,next_seq):
                    self.history_note = "接口未返回更早的消息，已保留所有去重结果。"
                    break
                msgid, anchor = next_id, next_seq
        if self.identity() != self._listed_account:
            raise ValueError("读取期间账号发生变更，请重新连接。")

    @staticmethod
    def _record(target, m):
        sender = m.get("sender") or {}
        parts = m.get("message")
        if isinstance(parts, list):
            types, text = [], []
            for part in parts:
                name, fields = part.get("type","other"), part.get("data") or {}
                label = LABEL.get(name, name)
                types.append(label)
                if name == "text":
                    text.append(str(fields.get("text","")))
                elif name == "at":
                    text.append("@" + str(fields.get("qq","")))
                else:
                    text.append("[" + label + ((" · " + str(fields["name"])) if fields.get("name") else "") + "]")
            body = "".join(text)
            typ = next((t for t in types if t != "文本"), "文本")
        else:
            body, typ = str(parts or m.get("raw_message") or ""), "文本"
        return dict(**target, time=m.get("time"), sender_uin=sender.get("user_id") or m.get("user_id"),
                   nickname=sender.get("card") or sender.get("nickname"), msg_id=m.get("message_id"), seq=m.get("message_seq"),
                   text=body, type_label=typ, role_at_send=m.get("role_at_send"),
                   extra={"segments":parts,"reported_sender_role":sender.get("role"),"source":"OneBot 历史接口"})
