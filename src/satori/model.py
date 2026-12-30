import mimetypes
import sys
import typing
from collections.abc import AsyncIterable, Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from enum import IntEnum
from os import PathLike
from pathlib import Path
from typing import IO, Any, ClassVar, Generic, Literal, TypeAlias, TypeVar
from typing_extensions import Self

from .element import Element, Emoji, transform
from .parser import Element as RawElement
from .parser import parse

if sys.version_info >= (3, 12):
    _generic_init_subclass = typing._generic_init_subclass
else:
    _generic_init_subclass = Generic.__init_subclass__.__func__


@dataclass(slots=True)
class ModelBase:
    __converter__: ClassVar[dict[str, Callable[[Any], Any]]] = {}
    _raw_data: dict[str, Any] = field(init=False, repr=False, compare=False, hash=False)

    @classmethod
    def before_parse(cls, raw: dict):
        pass

    @classmethod
    def parse(cls: type[Self], raw: dict) -> Self:
        data = {}
        cls.before_parse(raw)
        for name in cls.__dataclass_fields__:
            if name in raw and raw[name] is not None:
                if name in cls.__converter__:
                    data[name] = cls.__converter__[name](raw[name])
                else:
                    data[name] = raw[name]
        obj = cls(**data)  # type: ignore
        obj._raw_data = raw
        return obj

    def __init_subclass__(cls, **kwargs):
        has_converter = False
        converters = {}
        keys = set()
        for c in cls.__mro__[-1::-1]:
            if c is Generic:
                _generic_init_subclass(cls, **kwargs)
            if conv := getattr(c, "__converter__", None):
                has_converter = True
                converters.update(conv)
            keys.update(getattr(c, "__annotations__", {}).keys())
        cls.__converter__.update(converters)
        keys = frozenset({k for k in keys if not (k.startswith("_") and k not in {"_type", "_data"})})

        def parse1(cls_: type[Self], raw: dict, _keys=keys) -> Self:
            data = {k: v for k, v in raw.items() if k in _keys and v is not None}
            obj = cls_(**data)  # type: ignore
            obj._raw_data = raw
            return obj

        def parse2(cls_: type[Self], raw: dict, _keys=keys) -> Self:
            data = {}
            cls_.before_parse(raw)
            for name in _keys:
                if name in raw and raw[name] is not None:
                    if name in cls_.__converter__:
                        data[name] = cls_.__converter__[name](raw[name])
                    else:
                        data[name] = raw[name]
            obj = cls_(**data)  # type: ignore
            obj._raw_data = raw
            return obj

        if "parse" not in cls.__dict__:
            if has_converter:
                cls.parse = classmethod(parse2)  # type: ignore
            else:
                cls.parse = classmethod(parse1)  # type: ignore

    def dump(self) -> dict:
        raise NotImplementedError


class ChannelType(IntEnum):
    TEXT = 0
    DIRECT = 1
    CATEGORY = 2
    VOICE = 3


@dataclass(slots=True)
class Channel(ModelBase):
    id: str
    type: ChannelType = ChannelType.TEXT
    name: str | None = None
    parent_id: str | None = None

    __converter__ = {"type": ChannelType}

    def dump(self):
        res = {"id": self.id, "type": self.type.value}
        if self.name is not None:
            res["name"] = self.name
        if self.parent_id is not None:
            res["parent_id"] = self.parent_id
        return res


@dataclass(slots=True)
class Guild(ModelBase):
    id: str
    name: str | None = None
    avatar: str | None = None

    def dump(self):
        res = {"id": self.id}
        if self.name is not None:
            res["name"] = self.name
        if self.avatar is not None:
            res["avatar"] = self.avatar
        return res


@dataclass(slots=True)
class User(ModelBase):
    id: str
    name: str | None = None
    nick: str | None = None
    avatar: str | None = None
    is_bot: bool | None = None

    def dump(self):
        res: dict[str, Any] = {"id": self.id}
        if self.name is not None:
            res["name"] = self.name
        if self.nick is not None:
            res["nick"] = self.nick
        if self.avatar is not None:
            res["avatar"] = self.avatar
        if self.is_bot is not None:
            res["is_bot"] = self.is_bot
        return res


@dataclass(slots=True)
class Friend(ModelBase):
    user: User | None = None
    nick: str | None = None

    @property
    def remark(self) -> str | None:
        return self.nick

    __converter__ = {"user": User.parse}

    def dump(self):
        res = {}
        if self.user is not None:
            res["user"] = self.user.dump()
        if self.nick is not None:
            res["nick"] = self.nick
        return res


@dataclass(slots=True)
class Role(ModelBase):
    id: str
    name: str | None = None

    @classmethod
    def parse(cls, raw: str | dict):
        if isinstance(raw, str):
            return cls(id=raw)
        return cls(raw["id"], raw.get("name"))

    def dump(self):
        res = {"id": self.id}
        if self.name is not None:
            res["name"] = self.name
        return res


@dataclass(slots=True)
class Member(ModelBase):
    user: User | None = None
    nick: str | None = None
    avatar: str | None = None
    joined_at: datetime | None = None
    roles: list[Role] = field(default_factory=list)

    __converter__ = {
        "user": User.parse,
        "joined_at": lambda ts: datetime.fromtimestamp(int(ts) / 1000),
        "roles": lambda raw: [Role.parse(role) for role in raw],
    }  # noqa: E501

    def dump(self):
        res = {}
        if self.user:
            res["user"] = self.user.dump()
        if self.nick is not None:
            res["nick"] = self.nick
        if self.avatar is not None:
            res["avatar"] = self.avatar
        if self.joined_at is not None:
            res["joined_at"] = int(self.joined_at.timestamp() * 1000)
        if self.roles:
            res["roles"] = [role.dump() for role in self.roles]
        return res


class LoginStatus(IntEnum):
    OFFLINE = 0
    """离线"""
    ONLINE = 1
    """在线"""
    CONNECT = 2
    """正在连接"""
    DISCONNECT = 3
    """正在断开连接"""
    RECONNECT = 4
    """正在重新连接"""


@dataclass(slots=True, kw_only=True)
class Login(ModelBase):
    sn: int = 0
    status: LoginStatus = LoginStatus.ONLINE
    adapter: str = "satori"
    platform: str
    user: User
    features: list[str] = field(default_factory=list)

    __converter__ = {"user": User.parse, "status": LoginStatus}

    def dump(self):
        res: dict[str, Any] = {
            "sn": self.sn,
            "status": self.status.value,
            "adapter": self.adapter,
        }
        if self.platform:
            res["platform"] = self.platform
        if self.user:
            res["user"] = self.user.dump()
        if self.features:
            res["features"] = self.features
        return res

    @classmethod
    def before_parse(cls, raw: dict):
        if "self_id" in raw and "user" not in raw:
            raw["user"] = {"id": raw["self_id"]}

    @property
    def id(self) -> str:
        return self.user.id

    @property
    def identifier(self) -> str:
        return f"{self.platform}:{self.adapter}_{self.user.id}#{self.sn}"


@dataclass(slots=True, kw_only=True)
class LoginPartial(Login):
    platform: str | None = None
    user: User | None = None


@dataclass(slots=True)
class ArgvInteraction(ModelBase):
    name: str
    arguments: list
    options: Any

    def dump(self):
        return {"name": self.name, "arguments": self.arguments, "options": self.options}


@dataclass(slots=True)
class ButtonInteraction(ModelBase):
    id: str
    data: str | None = None

    def dump(self):
        res = {"id": self.id}
        if self.data is not None:
            res["data"] = self.data
        return res


class Opcode(IntEnum):
    EVENT = 0
    """事件 (接收)"""
    PING = 1
    """心跳 (发送)"""
    PONG = 2
    """心跳回复 (接收)"""
    IDENTIFY = 3
    """鉴权 (发送)"""
    READY = 4
    """鉴权成功 (接收)"""
    META = 5
    """元信息更新 (接收)"""


@dataclass(slots=True)
class Identify(ModelBase):
    token: str | None = None
    sn: int | None = None

    @classmethod
    def parse(cls, raw: dict):
        if "sequence" in raw and "sn" not in raw:
            raw["sn"] = raw["sequence"]
        return cls(token=raw.get("token"), sn=raw.get("sn"))

    @property
    def sequence(self) -> int | None:
        return self.sn

    def dump(self):
        return {k: v for k, v in (("token", self.token), ("sn", self.sn)) if v is not None}


@dataclass(slots=True)
class Ready(ModelBase):
    logins: list[LoginPartial]
    proxy_urls: list[str] = field(default_factory=list)

    __converter__ = {"logins": lambda raw: [LoginPartial.parse(login) for login in raw]}

    def dump(self):
        return {"logins": [login.dump() for login in self.logins], "proxy_urls": self.proxy_urls}


@dataclass(slots=True)
class MetaPayload(ModelBase):
    """Meta 信令"""

    proxy_urls: list[str]

    def dump(self):
        return {"proxy_urls": self.proxy_urls}


@dataclass(slots=True)
class Meta(ModelBase):
    """Meta 数据"""

    logins: list[LoginPartial]
    proxy_urls: list[str] = field(default_factory=list)

    __converter__ = {"logins": lambda raw: [LoginPartial.parse(login) for login in raw]}

    def dump(self):
        return {"logins": [login.dump() for login in self.logins], "proxy_urls": self.proxy_urls}


@dataclass(slots=True)
class EmojiObject(ModelBase):
    id: str
    name: str | None = None

    def dump(self):
        res = {"id": self.id}
        if self.name is not None:
            res["name"] = self.name
        return res

    def to_element(self) -> Emoji:
        return Emoji(self.id, self.name)


@dataclass(slots=True)
class MessageObject(ModelBase):
    id: str
    content: str = ""
    channel: Channel | None = None
    guild: Guild | None = None
    member: Member | None = None
    user: User | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    referrer: dict | None = None

    _parsed_message: list[Element] | None = field(init=False, default=None, repr=False, compare=False, hash=False)

    @classmethod
    def from_elements(
        cls,
        id: str,
        content: list[Element],
        channel: Channel | None = None,
        guild: Guild | None = None,
        member: Member | None = None,
        user: User | None = None,
        created_at: datetime | None = None,
        updated_at: datetime | None = None,
        referrer: dict | None = None,
    ):
        obj = cls(id, "".join(str(i) for i in content), channel, guild, member, user, created_at, updated_at, referrer)
        obj._parsed_message = content
        return obj

    @property
    def message(self) -> list[Element]:
        if self._parsed_message is not None:
            return self._parsed_message
        self._parsed_message = msg = transform(parse(self.content))
        return msg

    @message.setter
    def message(self, value: list[Element]):
        self._parsed_message = value
        self.content = "".join(str(i) for i in value)

    @classmethod
    def before_parse(cls, raw: dict):
        if "elements" in raw and "content" not in raw:
            content = [RawElement.parse_raw(item) for item in raw["elements"]]
            raw["content"] = "".join(str(i) for i in content)

    __converter__ = {
        "channel": Channel.parse,
        "guild": Guild.parse,
        "member": Member.parse,
        "user": User.parse,
        "created_at": lambda ts: datetime.fromtimestamp(int(ts) / 1000),
        "updated_at": lambda ts: datetime.fromtimestamp(int(ts) / 1000),
    }

    def dump(self):
        res: dict[str, Any] = {"id": self.id, "content": self.content}
        if self.channel:
            res["channel"] = self.channel.dump()
        if self.guild:
            res["guild"] = self.guild.dump()
        if self.member:
            res["member"] = self.member.dump()
        if self.user:
            res["user"] = self.user.dump()
        if self.created_at is not None:
            res["created_at"] = int(self.created_at.timestamp() * 1000)
        if self.updated_at is not None:
            res["updated_at"] = int(self.updated_at.timestamp() * 1000)
        if self.referrer is not None:
            res["referrer"] = self.referrer
        return res


@dataclass(slots=True)
class Event(ModelBase):
    type: str
    timestamp: datetime
    login: Login
    argv: ArgvInteraction | None = None
    button: ButtonInteraction | None = None
    channel: Channel | None = None
    guild: Guild | None = None
    member: Member | None = None
    message: MessageObject | None = None
    operator: User | None = None
    role: Role | None = None
    user: User | None = None
    referrer: dict | None = None
    emoji: EmojiObject | None = None

    _type: str | None = None
    _data: dict | None = None

    sn: int = 0

    __converter__ = {
        "timestamp": lambda ts: datetime.fromtimestamp(int(ts) / 1000),
        "argv": ArgvInteraction.parse,
        "button": ButtonInteraction.parse,
        "channel": Channel.parse,
        "guild": Guild.parse,
        "login": LoginPartial.parse,
        "member": Member.parse,
        "message": MessageObject.parse,
        "operator": User.parse,
        "role": Role.parse,
        "user": User.parse,
        "emoji": EmojiObject.parse,
    }

    @classmethod
    def before_parse(cls, raw: dict):
        if "id" in raw and "sn" not in raw:
            raw["sn"] = raw["id"]

        if "platform" in raw and "self_id" in raw and "login" not in raw:
            raw["login"] = {
                "sn": 0,
                "platform": raw["platform"],
                "user": {"id": raw["self_id"]},
                "status": LoginStatus.ONLINE,
            }
        if "self_id" in raw and not raw.get("login", {}).get("user"):
            if "login" not in raw:
                raw["login"] = {"sn": 0, "status": LoginStatus.ONLINE, "platform": raw.get("platform", "unknown")}
            raw["login"]["user"] = {"id": raw["self_id"]}

    @property
    def platform(self):
        return self.login.platform

    @property
    def self_id(self):
        return self.login.id

    def dump(self):
        res = {
            "sn": self.sn,
            "type": self.type,
            "timestamp": int(self.timestamp.timestamp() * 1000),
            "login": self.login.dump(),
        }
        if self.argv:
            res["argv"] = self.argv.dump()
        if self.button:
            res["button"] = self.button.dump()
        if self.channel:
            res["channel"] = self.channel.dump()
        if self.guild:
            res["guild"] = self.guild.dump()
        if self.login:
            res["login"] = self.login.dump()
        if self.member:
            res["member"] = self.member.dump()
        if self.message:
            res["message"] = self.message.dump()
        if self.operator:
            res["operator"] = self.operator.dump()
        if self.role:
            res["role"] = self.role.dump()
        if self.user:
            res["user"] = self.user.dump()
        if self.referrer is not None:
            res["referrer"] = self.referrer
        if self.emoji:
            res["emoji"] = self.emoji.dump()
        if self._type is not None:
            res["_type"] = self._type
        if self._data is not None:
            res["_data"] = self._data
        return res


T = TypeVar("T", bound=ModelBase)


@dataclass(slots=True)
class PageResult(ModelBase, Generic[T]):
    data: list[T]
    next: str | None = None

    @classmethod
    def parse(cls, raw: dict, parser: Callable[[dict], T] | None = None) -> "PageResult[T]":
        data = [(parser or ModelBase.parse)(item) for item in raw["data"]]
        return cls(data, raw.get("next"))  # type: ignore

    def dump(self):
        res: dict = {"data": [item.dump() for item in self.data]}
        if self.next is not None:
            res["next"] = self.next
        return res


@dataclass(slots=True)
class PageDequeResult(PageResult[T]):
    prev: str | None = None

    @classmethod
    def parse(cls, raw: dict, parser: Callable[[dict], T] | None = None) -> "PageDequeResult[T]":
        data = [(parser or ModelBase.parse)(item) for item in raw["data"]]
        return cls(data, raw.get("next"), raw.get("prev"))  # type: ignore

    def dump(self):
        res: dict = {"data": [item.dump() for item in self.data]}
        if self.next is not None:
            res["next"] = self.next
        if self.prev is not None:
            res["prev"] = self.prev
        return res


class IterablePageResult(Generic[T], AsyncIterable[T], Awaitable[PageResult[T]]):
    def __init__(self, func: Callable[[str | None], Awaitable[PageResult[T]]], initial_page: str | None = None):
        self.func = func
        self.next_page = initial_page

    def __await__(self):
        return self.func(self.next_page).__await__()

    def __aiter__(self):
        async def _gen():
            while True:
                result = await self.func(self.next_page)
                for item in result.data:
                    yield item
                self.next_page = result.next
                if not self.next_page:
                    break

        return _gen()


Direction: TypeAlias = Literal["before", "after", "around"]
Order: TypeAlias = Literal["asc", "desc"]


@dataclass(slots=True)
class Upload:
    file: bytes | IO[bytes] | PathLike
    mimetype: str = "image/png"
    name: str | None = None

    def __post_init__(self):
        if isinstance(self.file, PathLike):
            self.mimetype = mimetypes.guess_type(str(self.file))[0] or self.mimetype
            self.name = Path(self.file).name

    def dump(self):
        file = self.file

        if isinstance(file, PathLike):
            file = open(file, "rb")

        return {"value": file, "filename": self.name, "content_type": self.mimetype}
