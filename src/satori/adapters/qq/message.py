from __future__ import annotations

import asyncio
import base64
import json
import random
import re
from datetime import datetime, timezone
from hashlib import md5, sha1
from urllib.parse import quote

from loguru import logger

from satori.element import Custom, E, Element, Quote, Raw
from satori.model import Login, MessageObject
from satori.parser import Element as RawElement
from satori.parser import parse, select

from ...exception import ActionFailed
from .ark import parse_qq_ark
from .exception import AuditException
from .markdown import extract_markdown_text
from .utils import DequeDict, QQBotNetwork, parse_file_uri

_BASE64_RE = re.compile(r"^data:([\w/.+-]+);base64,")
MAX_FILESIZE_ONCE = 10 * 1024 * 1024  # 10MB
BUTTON_STYLES = {
    "grey": 0,
    "secondary": 0,
    "blue": 1,
    "primary": 1,
    "success": 1,
    "info": 2,
    "warning": 3,
    "danger": 3,
    "link": 4,
}


def escape(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def unescape(s: str) -> str:
    return s.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")


def escape_markdown(s: str) -> str:
    return re.sub(r"([\\`*_[_~`\]\-(#!>])", r"\\\1", s)


def handle_text(msg: str):
    text_begin = 0
    msg = msg.replace("@everyone", "")
    msg = re.sub(r"\<qqbot-at-everyone\s/\>", "", msg)
    for embed in re.finditer(
        r"\<(?P<type>(?:@|#|emoji:))!?(?P<id>\w+?)\>|"
        r"\<(?P<type1>qqbot-at-user) id=\"(?P<id1>\w+)\"\s/\>|"
        r"\<faceType=(?P<faceType>\d+),faceId=\"(?P<faceId>\d+)\",ext=\"[\w\=]+\"\>",
        msg,
    ):
        if content := msg[text_begin : embed.pos + embed.start()]:
            yield {"type": "text", "text": unescape(content)}
        text_begin = embed.pos + embed.end()
        if embed["type"] == "@":
            yield {"type": "mention_user", "user_id": embed.group("id")}
        elif embed["type"] == "#":
            yield {"type": "mention_channel", "channel_id": embed.group("id")}
        elif embed["type"] == "emoji":
            yield {"type": "emoji", "id": embed.group("id")}
        elif embed["type1"] == "qqbot-at-user":
            yield {"type": "mention_user", "user_id": embed.group("id1")}
        elif embed.group("faceType") and embed["faceId"] != "0":
            yield {"type": "emoji", "id": embed["faceId"]}
    if content := msg[text_begin:]:
        yield {"type": "text", "text": unescape(content)}


def form_data(message: dict):
    if not (file_image := message.pop("file_image", None)):
        return "post", message
    files = {"file_image": {"value": file_image, "content_type": None, "filename": "file_image"}}
    data_ = {}
    for key, value in message.items():
        if isinstance(value, (list, dict)):
            files[key] = {
                "value": json.dumps({key: value}).encode("utf-8"),
                "content_type": "application/json",
                "filename": f"{key}.json",
            }
        else:
            data_[key] = value
    return "multipart", {"files": files, "data": data_}


def remove_empty(d: dict):
    return {k: (remove_empty(v) if isinstance(v, dict) else v) for k, v in d.items() if v is not None}


def inlinecmd_url(text: str, enter: bool = False, reply: bool = False):
    cmd = quote(text).replace("(", "%28").replace(")", "%29")
    return f"mqqapi://aio/inlinecmd?command={cmd}&enter={str(enter).lower()}&reply={str(reply).lower()}"


def inlinecmd(text: str, show: str, enter: bool = False, reply: bool = False):
    return f"[{show or text}]({inlinecmd_url(text, enter, reply)})"


class QQBotMessageEncoder:
    def __init__(self, login: Login, net: QQBotNetwork, channel_id: str, referrer: dict | None = None):
        self.login = login
        self.net = net
        self.channel_id = channel_id
        self.referrer = referrer
        self.results: list[MessageObject] = []
        self._raw_content = ""

    async def send(self, content: str):
        self._raw_content = content
        msg = parse(content)
        btns = select(msg, "button")
        btns = [btn for btn in btns if btn.tag() != "link" and not btn.attrs.get("id")]
        for btn in btns:
            btn.attrs["id"] = random.randbytes(8).hex()
        await self.render(msg)
        await self.flush()
        return self.results

    async def flush(self): ...
    async def visit(self, element: RawElement): ...

    async def render(self, elements: list[RawElement]):
        for element in elements:
            await self.visit(element)


class QQGuildMessageEncoder(QQBotMessageEncoder):
    def __init__(self, login: Login, net: QQBotNetwork, channel_id: str, referrer: dict | None = None):
        super().__init__(login, net, channel_id, referrer)
        self.reference = ""
        self.content = ""
        self.file_url = ""
        self.file_data = {}  # value, content_type, filename

    async def flush(self):
        if not self.content.strip() and not self.file_url and not self.file_data:
            return
        is_direct = "_" in self.channel_id or (self.referrer and self.referrer.get("direct", False))
        endpoint = f"channels/{self.channel_id}/messages"
        if is_direct:
            endpoint = f"dms/{self.channel_id.split('_')[0]}/messages"
        msg_id = self.referrer.get("msg_id") if self.referrer else None
        msg_seq = self.referrer.get("msg_seq") if self.referrer else None
        if isinstance(msg_seq, int) and msg_seq >= 5:
            return
        try:
            if self.file_data:
                files = {"file_image": self.file_data}
                message = {
                    "content": self.content,
                    "message_reference": {"message_id": self.reference} if self.reference else None,
                    "msg_id": msg_id,
                }
                message = remove_empty(message)
                data_ = {}
                for key, value in message.items():
                    if isinstance(value, (list, dict)):
                        files[key] = {
                            "value": json.dumps({key: value}).encode("utf-8"),
                            "content_type": "application/json",
                            "filename": f"{key}.json",
                        }
                    else:
                        data_[key] = value
                resp = await self.net.call_api("multipart", endpoint, {"files": files, "data": data_})
            else:
                message = {
                    "content": self.content,
                    "message_reference": {"message_id": self.reference} if self.reference else None,
                    "image": self.file_url if self.file_url else None,
                    "msg_id": msg_id,
                }
                message = remove_empty(message)
                resp = await self.net.call_api("post", endpoint, message)
            referrer = self.referrer.copy() if self.referrer else {}
            referrer |= {
                "msg_id": msg_id,
                "msg_seq": (msg_seq + 1) if isinstance(msg_seq, int) else 0,
            }
            self.results.append(MessageObject(resp["id"], self._raw_content, referrer=referrer))
        except AuditException as e:
            audit_res = await e.get_audit_result()
            if not audit_res or not audit_res.message_id:
                logger.error(f"Failed to send message to {self.channel_id}: {self._raw_content}")
            else:
                referrer = self.referrer.copy() if self.referrer else {}
                referrer |= {
                    "msg_id": msg_id,
                    "msg_seq": (msg_seq + 1) if isinstance(msg_seq, int) else 0,
                }
                self.results.append(MessageObject(audit_res.message_id, self._raw_content, referrer=referrer))
        except Exception as e:
            logger.error(f"Failed to send message to {self.channel_id}: {self._raw_content}\nError: {e}")
        self.content = ""
        self.file_url = ""
        self.file_data = {}
        self.reference = ""

    async def visit(self, element: RawElement):
        type_, attrs, children = element.type, element.attrs, element.children
        match type_:
            case "text":
                self.content += attrs["text"]
            case "at":
                self.content += (
                    "<qqbot-at-everyone />"
                    if "type" in attrs and attrs["type"] == "all"
                    else f"<qqbot-at-user id=\"{attrs['id']}\" />"
                )
            case "br":
                self.content += "\n"
            case "p":
                if not self.content.endswith("\n"):
                    self.content += "\n"
                await self.render(children)
                if not self.content.endswith("\n"):
                    self.content += "\n"
            case "sharp":
                self.content += f"<#{attrs['id']}>"
            case "quote":
                self.reference = attrs["id"]
                await self.flush()
            case "message":
                await self.flush()
                await self.render(children)
                await self.flush()
            case "img" | "image":
                if attrs.get("src") or attrs.get("url"):
                    await self.flush()
                    self.resolve_file(attrs)
                    await self.flush()
            case "qq:emoji" | "emoji":
                self.content += f"<emoji:{attrs['id']}>"
            case _:
                await self.render(children)

    def resolve_file(self, attrs: dict, download: bool = False):
        url = attrs.get("url") or attrs["src"]
        is_uri = url.startswith("file://")
        b64_match = _BASE64_RE.match(url)
        if not download and not is_uri and not b64_match:
            self.file_url = url
            self.file_data = {}
        else:
            self.file_url = ""
            if b64_match:
                b64_data = url[len(b64_match.group(0)) :]
                data = base64.b64decode(b64_data)
                content_type = b64_match.group(1)
                filename = f"file.{content_type.split('/')[-1]}"
            else:
                path = parse_file_uri(url)
                data = path.read_bytes()
                filename = path.name
                content_type = None
            self.file_data = {"value": data, "content_type": content_type, "filename": filename}


MARKDOWN_MODIFIERS = {
    "**": ["b", "strong"],
    "~~": ["s", "del"],
    "_": ["i", "em"],
    "`": ["code"],
    # "/": ["u", "ins"],
    # "==": ["mark"],
}


class QQGroupMessageEncoder(QQBotMessageEncoder):
    def __init__(self, login: Login, net: QQBotNetwork, channel_id: str, referrer: dict | None = None):
        super().__init__(login, net, channel_id, referrer)
        self.use_markdown = False
        self.in_markdown = 0
        self.ark_payload: dict | None = None
        self.card_payload: dict | None = None
        self.content = ""
        self.blockquote_depth = 0
        self.blockquote_line_start = True
        self.reference = ""
        self.attachment: dict | None = None
        self.rows: list[list[dict]] = []
        self.md_templates: dict | None = None
        # self.file_url = ""
        # self.file_data = {}  # value, content_type, filename

    async def flush(self):
        if (
            not self.content
            and not self.attachment
            and not self.rows
            and not self.ark_payload
            and not self.card_payload
        ):
            self.reset()
            return
        self.strip_buttons()
        event_id = self.referrer.get("event_id") if self.referrer else None
        msg_id = self.referrer.get("msg_id") if self.referrer else None
        msg_seq = self.referrer.get("msg_seq") if self.referrer else None
        msg_scene = self.referrer.get("msg_scene", {}) if self.referrer else {}
        exts = msg_scene.get("ext", [])
        refidx = {k: v for k, _, v in (ext.partition("=") for ext in exts)}.get("msg_idx", "")
        data = {
            "message_reference": (
                {
                    "message_id": (
                        self.reference
                        if self.reference.startswith("REFIDX")
                        else IDX_MAPPING.get(self.reference, refidx)
                    )
                }
                if self.reference
                else None
            ),
            "event_id": event_id,
            "msg_id": msg_id,
            "msg_seq": (msg_seq + 1) if isinstance(msg_seq, int) else 0,
            "content": self.content,
            "msg_type": 0,
        }
        if self.attachment:
            if not self.content:
                self.content = " "
            data["media"] = self.attachment
            data["msg_type"] = 7
        elif self.use_markdown:
            data["msg_type"] = 2
            del data["content"]
            data["markdown"] = {
                "content": self.content or " ",  # escape_markdown(self.content) or " ",
                **(self.md_templates or {}),
            }
            if self.rows:
                data["keyboard"] = {"content": {"rows": self.export_buttons()}}
        if self.ark_payload:
            data["content"] = " "
            data.pop("markdown", None)
            data.update(self.ark_payload)
        elif self.card_payload:
            data["content"] = " "
            data.pop("markdown", None)
            data.update(self.card_payload)
        try:
            if self.channel_id.startswith("private:") or (self.referrer and self.referrer.get("direct", False)):
                endpoint = f"v2/users/{self.channel_id.split(':',1)[-1]}/messages"
            else:
                endpoint = f"v2/groups/{self.channel_id}/messages"
            try:
                resp = await self.net.call_api("post", endpoint, remove_empty(data))
            except ActionFailed:
                data["msg_seq"] = (
                    data["msg_seq"] + (hash(self.channel_id) % 0x7FFFFFF) + int(datetime.now(timezone.utc).timestamp())
                )
                resp = await self.net.call_api("post", endpoint, remove_empty(data))
            referrer = self.referrer.copy() if self.referrer else {}
            referrer |= {
                "event_id": event_id,
                "msg_id": msg_id,
                "msg_seq": data["msg_seq"],
            }
            if "ext_info" in resp:
                referrer["ref_idx"] = resp["ext_info"].get("ref_idx")
            self.results.append(MessageObject(resp["id"], self._raw_content, referrer=referrer))
        except AuditException as e:
            audit_res = await e.get_audit_result()
            if not audit_res or not audit_res.message_id:
                logger.error(f"Failed to send message to {self.channel_id}: {self._raw_content}")
            else:
                referrer = self.referrer.copy() if self.referrer else {}
                referrer |= {
                    "event_id": event_id,
                    "msg_id": msg_id,
                    "msg_seq": data["msg_seq"],
                }
                self.results.append(MessageObject(audit_res.message_id, self._raw_content, referrer=referrer))
        except Exception as e:
            logger.error(f"Failed to send message to {self.channel_id}: {self._raw_content}\nError: {e!r}")
        self.reset()

    def reset(self):
        self.content = ""
        self.blockquote_line_start = True
        self.reference = ""
        self.attachment = None
        self.ark_payload = None
        self.card_payload = None
        self.use_markdown = False
        self.in_markdown = 0
        self.md_templates = None
        self.rows = []

    async def send_file(self, type_: str, attrs: dict) -> dict | None:
        url = attrs.get("url") or attrs["src"]
        filename = attrs.get("name") or attrs.get("title")
        is_uri = url.startswith("file://")
        b64_match = _BASE64_RE.match(url)
        file_type = 0
        match type_:
            case "img" | "image":
                file_type = 1
            case "video":
                file_type = 2
            case "audio":
                file_type = 3
            case _:
                file_type = 4
        req: dict = {
            "file_type": file_type,
            "srv_send_msg": False,
        }
        file_data = None
        raw_data = None
        if b64_match:
            file_data = url[len(b64_match.group(0)) :]
            raw_data = base64.b64decode(file_data)
        elif is_uri:
            path = parse_file_uri(url)
            filename = filename or path.name
            raw_data = path.read_bytes()
            file_data = base64.b64encode(raw_data).decode("utf-8")
        if not file_data:
            req["url"] = url
        else:
            req["file_data"] = file_data
        if filename:
            req["file_name"] = filename

        if raw_data and len(raw_data) > MAX_FILESIZE_ONCE:
            # 走分片上传
            return await self._send_file_chunked(raw_data, file_type, filename)

        if self.channel_id.startswith("private:") or (self.referrer and self.referrer.get("direct", False)):
            endpoint = f"v2/users/{self.channel_id.split(':',1)[-1]}/files"
        else:
            endpoint = f"v2/groups/{self.channel_id}/files"
        try:
            resp = await self.net.call_api("post", endpoint, req)
            return resp
        except Exception as e:
            logger.error(f"Failed to upload file to {self.channel_id}: {url}\nError: {e!r}")
            return None

    async def _send_file_chunked(self, raw: bytes, file_type: int, filename: str | None = None):
        req: dict = {
            "file_type": file_type,
            "file_name": filename or "file",
            "file_size": len(raw),
            "md5": md5(raw).hexdigest(),
            "sha1": sha1(raw).hexdigest(),
        }
        buffer = memoryview(raw)
        first_part = buffer[:MAX_FILESIZE_ONCE]
        req["md5_10m"] = md5(first_part).hexdigest()
        if self.channel_id.startswith("private:") or (self.referrer and self.referrer.get("direct", False)):
            endpoint = f"v2/users/{self.channel_id.split(':', 1)[-1]}/files"
            prepare_endpoint = f"v2/users/{self.channel_id.split(':', 1)[-1]}/upload_prepare"
            finish_endpoint = f"v2/users/{self.channel_id.split(':', 1)[-1]}/upload_part_finish"
        else:
            endpoint = f"v2/groups/{self.channel_id}/files"
            prepare_endpoint = f"v2/groups/{self.channel_id}/upload_prepare"
            finish_endpoint = f"v2/groups/{self.channel_id}/upload_part_finish"
        try:
            prepare_resp = await self.net.call_api("post", prepare_endpoint, req)
        except Exception as e:
            logger.error(f"Failed to prepare file upload to {self.channel_id}: {filename}\nError: {e}")
            return None

        async def _put(url, data):
            async with self.net.session.put(url, data=data) as rp:
                rp.raise_for_status()
                return

        upload_id = prepare_resp["upload_id"]
        base_block_size = int(prepare_resp["block_size"])
        chunks = bytearray(raw)
        parts = prepare_resp["parts"]
        concurrency = prepare_resp["upload_config"]["concurrency"]
        sent = 0
        while parts:
            batch = parts[:concurrency]
            parts = parts[concurrency:]
            tasks = []
            finish = []
            for part in batch:
                index = part["index"]
                block_size = int(part.get("block_size") or base_block_size)
                chunk = chunks[sent : sent + block_size]
                sent += block_size
                tasks.append(_put(part["presigned_url"], chunk))
                req = {
                    "upload_id": upload_id,
                    "part_index": index,
                    "block_size": block_size,
                    "md5": md5(chunk).hexdigest(),
                }
                finish.append(self.net.call_api("post", finish_endpoint, req))
            if concurrency > 1:
                await asyncio.gather(*tasks)
                await asyncio.gather(*finish)
            else:
                await tasks[0]
                await finish[0]
        try:
            resp = await self.net.call_api("post", endpoint, {"upload_id": upload_id})
            return resp
        except Exception as e:
            logger.error(f"Failed to finalize file upload to {self.channel_id}: {filename}\nError: {e}")
            return None

    def _ensure_markdown(self):
        if not self.use_markdown:
            self.content = escape_markdown(self.content)
            self.use_markdown = True

    def _append_content(self, text: str):
        if not text:
            return
        if not self.blockquote_depth:
            self.content += text
            return
        prefix = ">" * self.blockquote_depth + " "
        for char in text:
            if self.blockquote_line_start and char != "\n":
                self.content += prefix
                self.blockquote_line_start = False
            self.content += char
            if char == "\n":
                self.blockquote_line_start = True

    async def visit(self, element: RawElement):
        type_, attrs, children = element.type, element.attrs, element.children
        if ark_payload := parse_qq_ark(element):
            await self.flush()
            self.ark_payload = ark_payload
            await self.flush()
        match type_:
            case "text":
                self._append_content(
                    escape_markdown(attrs["text"]) if self.use_markdown and not self.in_markdown else attrs["text"]
                )
            case "at":
                if not self.reference:
                    self._ensure_markdown()
                if attrs.get("id"):
                    self._append_content(f"<qqbot-at-user id=\"{attrs['id']}\" />")
                elif attrs.get("type"):
                    self._append_content("<qqbot-at-everyone />")
                else:
                    await self.render(children)
            case "qq:inlinecmd":
                self._ensure_markdown()
                self._append_content("[")
                length = len(self.content)
                await self.render(children)
                inline_data = attrs.copy()
                if "text" not in inline_data:
                    inline_data["text"] = self.content[length:]
                self._append_content(f"]({inlinecmd_url(**inline_data)})")
            case "a":
                if attrs.get("href"):
                    self._ensure_markdown()
                    self._append_content("[")
                    await self.render(children)
                    self._append_content(f"]({attrs['href']})")
            case "img" | "image" | "file":
                if attrs.get("src") or attrs.get("url"):
                    if self.use_markdown:
                        alt = attrs.get("title") or attrs.get("name") or attrs.get("alt") or ""
                        url = attrs.get("url") or attrs.get("src")
                        if attrs.get("width") and attrs.get("height"):
                            alt += f" #{attrs['width']}px #{attrs['height']}px"
                        self._append_content(f"![{alt}]({url})")
                    else:
                        await self.flush()
                        if data := (await self.send_file(type_, attrs)):
                            self.attachment = data
            case "file":
                if attrs.get("src") or attrs.get("url"):
                    await self.flush()
                    if data := (await self.send_file(type_, attrs)):
                        self.attachment = data
            case "video" | "audio":
                if attrs.get("src") or attrs.get("url"):
                    await self.flush()
                    if data := (await self.send_file(type_, attrs)):
                        self.attachment = data
                    await self.flush()
            case "br":
                self._append_content("\n")
            case "p":
                if not self.content.endswith("\n"):
                    self._append_content("\n")
                await self.render(children)
                if not self.content.endswith("\n"):
                    self._append_content("\n")
            case "button-group" | "qq:button-group":
                self._ensure_markdown()
                self.rows.append([])
                await self.render(children)
                self.rows.append([])
            case "button" | "qq:button":
                self._ensure_markdown()
                last = self.last_row()
                last.append(self.decode_button(attrs, extract_markdown_text(children)))
            case "markdown" | "qq:markdown":
                if self.attachment:
                    await self.flush()
                self._ensure_markdown()
                self.in_markdown += 1
                await self.render(children)
                self.in_markdown -= 1
                if type_ == "qq:markdown" and attrs.get("template_id") or attrs.get("templateId"):
                    tid = attrs.get("template_id") or attrs.get("templateId")
                    self.md_templates = {
                        "custom_template_id": tid,
                        "params": [
                            {"key": k, "value": v} for k, v in attrs.items() if k != "template_id" and k != "templateId"
                        ],
                    }
            case "qq:cmd-enter":
                self.use_markdown = True
                self._append_content(RawElement("qqbot-cmd-enter", attrs, []).dumps())
            case "qq:cmd-input":
                self.use_markdown = True
                self._append_content(RawElement("qqbot-cmd-input", attrs, []).dumps())
            case "message":
                await self.flush()
                await self.render(children)
                await self.flush()
            case "qq:card":
                await self.flush()
                self.card_payload = {
                    "msg_type": 8,
                    "card": {
                        "type": "tuwen",
                        "content": {
                            "title": attrs["title"],
                            "description": attrs["description"],
                            "url": attrs["url"],
                            "pic_url": attrs["pic_url"],
                        },
                    },
                }
                await self.flush()
            case "quote":
                self.reference = attrs["id"]
            case "blockquote":
                self._ensure_markdown()
                if self.content and not self.content.endswith("\n"):
                    self._append_content("\n")

                self.blockquote_depth += 1
                self.blockquote_line_start = True

                await self.render(children)

                if not self.content.endswith("\n"):
                    self._append_content("\n")
                self.blockquote_depth -= 1
                self.blockquote_line_start = True
            case _:
                for delimiter, types in MARKDOWN_MODIFIERS.items():
                    if type_ in types:
                        self._ensure_markdown()
                        self._append_content(delimiter)
                        await self.render(children)
                        self._append_content(delimiter)
                        return
                await self.render(children)

    def last_row(self) -> list[dict]:
        if not self.rows:
            self.rows.append([])
        last = self.rows[-1]
        if len(last) >= 5:
            self.rows.append([])
            last = self.rows[-1]
        return last

    def strip_buttons(self):
        if self.rows and not self.rows[-1]:
            self.rows.pop()

    def export_buttons(self):
        return [{"buttons": row} for row in self.rows]

    def decode_button(self, attrs: dict, label: str) -> dict:
        attr_action = attrs["action"] if attrs.get("action") else {}
        attr_render = attrs["render"] if attrs.get("render") else {}
        attr_permission = (
            attrs["permission"]
            if attrs.get("permission")
            else attr_action["permission"] if attr_action.get("permission") else {}
        )

        typ = attrs.get("type") or attr_action.get("type")
        text = attrs.get("text")
        action_data = attrs.get("data") or attr_action.get("data")
        if not action_data:
            if typ == "link" or typ == 0:
                action_data = attrs.get("href") or attr_action.get("data") or ""
            else:
                action_data = text or label or attrs["id"]
        display = attr_render.get("label") or label or text or action_data
        result = {
            "render_data": {
                "label": display or "",
                "visited_label": display or "",
                "style": attr_render.get("style", BUTTON_STYLES.get(attrs.get("theme", "grey"), 1)),
            },
            "action": {
                "type": typ if isinstance(typ, int) else 0 if typ == "link" else 1 if typ == "action" else 2,
                "permission": attr_permission or {"type": 2},
                "data": action_data or "",
                **({"enter": True} if typ != "link" and typ != 0 else {}),
            },
            **({"id": attrs["id"]} if attrs.get("id") else {}),
        }
        result["action"].update(attr_action)
        result["render_data"].update(attr_render)
        if not result["render_data"]["label"]:
            result["render_data"]["label"] = str(result["action"]["data"] or "")
        if not result["render_data"]["visited_label"]:
            result["render_data"]["visited_label"] = result["render_data"]["label"]
        return result


def _decode_attachment(attachment: dict) -> Element:
    if "content_type" not in attachment:
        return E.image(url=attachment["url"])
    mime = attachment["content_type"]
    if mime.startswith("image/"):
        return E.image(
            url=attachment["url"],
            mime=mime,
            name=attachment.get("filename"),
            height=attachment.get("height"),
            width=attachment.get("width"),
        )
    elif mime.startswith("audio/"):
        return E.audio(
            url=attachment["url"], mime=mime, name=attachment.get("filename"), duration=attachment.get("duration")
        )
    elif mime.startswith("video/"):
        return E.video(
            url=attachment["url"],
            mime=mime,
            name=attachment.get("filename"),
            height=attachment.get("height"),
            width=attachment.get("width"),
            duration=attachment.get("duration"),
        )
    else:
        return E.file(
            url=attachment["url"], mime=mime, name=attachment.get("filename"), extra={"size": attachment.get("size")}
        )


def decode_segments(event: dict) -> list[Element]:
    result: list[Element] = []
    if message_reference := event.get("message_reference"):
        result.append(E.quote(message_reference["message_id"]))
    if event.get("mention_everyone", False):
        result.append(E.at_all())
    if "content" in event:
        for i in handle_text(event["content"]):
            seg_type = i["type"]
            if seg_type == "text":
                result.append(E.text(i["text"]))
            elif seg_type == "mention_user":
                current_idx = len(result) - 1
                if i["user_id"] == "all":
                    result.append(E.at_all())
                else:
                    result.append(E.at(i["user_id"]))
                if current_idx >= 0 and isinstance(text := result[current_idx], E.text) and not text.text.strip():
                    result.pop(current_idx)
            elif seg_type == "mention_channel":
                result.append(E.sharp(i["channel_id"]))
            elif seg_type == "emoji":
                result.append(E.emoji(i["id"]))
    if attachments := event.get("attachments"):
        for i in attachments:
            result.append(_decode_attachment(i))
    if embeds := event.get("embeds"):
        for i in embeds:
            result.append(Custom("qq:embed", i))
    if ark := event.get("ark"):
        result.append(Custom("qq:ark", children=[Raw(json.dumps(ark, ensure_ascii=False))]))
    return result


def decode_reply(msg_element: dict, msg_idx: str | None) -> Quote:
    elements: list[Element] = []
    idx = msg_element.get("msg_idx") or msg_idx
    if idx and (obj := MESSAGE_MAPPING.get(idx)) and obj.user:
        elements.append(E.author(id=obj.user.id, name=obj.user.name, avatar=obj.user.avatar))
        elements.extend(obj.message)
        return Quote(idx, content=elements)
    if "author" in msg_element:
        name = msg_element["author"]["username"]
        elements.append(E.author(id=msg_element["author"].get("id", name), name=name))
    for i in handle_text(msg_element["content"]):
        seg_type = i["type"]
        if seg_type == "text":
            elements.append(E.text(i["text"]))
        elif seg_type == "mention_user":
            if i["user_id"] == "all":
                elements.append(E.at_all())
            else:
                elements.append(E.at(i["user_id"]))
        elif seg_type == "mention_channel":
            elements.append(E.sharp(i["channel_id"]))
        elif seg_type == "emoji":
            elements.append(E.emoji(i["id"]))
    if attachments := msg_element.get("attachments"):
        for i in attachments:
            elements.append(_decode_attachment(i))
    return Quote(idx, content=elements)


IDX_MAPPING: DequeDict[str, str] = DequeDict(1024)
MESSAGE_MAPPING: DequeDict[str, MessageObject] = DequeDict(1024)
