import dataclasses
import sys
from base64 import b64encode
from collections.abc import Callable, Sequence
from dataclasses import MISSING, InitVar, dataclass, field
from io import BytesIO
from pathlib import Path
from types import UnionType
from typing import Any, ClassVar, Final, TypeVar, Union, final, get_args, get_origin, overload
from typing_extensions import Self, override

from ._vendor.fleep import get
from .parser import Element as RawElement
from .parser import convert_case, escape, parse
from .parser import select as select_raw
from .utils import decode

TE = TypeVar("TE", bound="Element")


def conv_bool(v: str | bool | None) -> bool | None:
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if v.lower() not in {"true", "false"}:
        raise ValueError(v)
    return v.lower() == "true"


@dataclass(repr=False, slots=True)
class Element:
    _extra_attrs: dict[str, Any] = field(init=False, default_factory=dict)
    _children: list["Element"] = field(init=False, default_factory=list)

    __names__: ClassVar[tuple[str, ...]]
    __element_type__: ClassVar[str]
    __convert_fields__: ClassVar[dict[str, bool | Callable[[str], Any]]]

    @property
    def _attrs(self):
        return {k: object.__getattribute__(self, k) for k in self.__convert_fields__} | self._extra_attrs

    def __init_subclass__(cls, **kwargs):
        convert_fields = {}
        for base in cls.__mro__:
            if hasattr(base, "__convert_fields__"):
                convert_fields.update(base.__convert_fields__)
        annotations = cls.__annotations__
        for name, typ in annotations.items():
            if name.startswith("_") or isinstance(typ, InitVar):
                continue
            # _type = get_args(typ)[0] if hasattr(typ, "__origin__") else typ
            orig = get_origin(typ)
            if orig in (Union, UnionType):
                args = get_args(typ)
                if len(args) == 2 and type(None) in args:
                    _type = args[0] if args[1] is type(None) else args[1]
                else:
                    _type = args[0]
            else:
                _type = typ
            if _type is bool:
                convert_fields[name] = conv_bool
            elif (get_origin(_type) or _type) in (list, dict):
                convert_fields[name] = decode
            else:
                convert_fields[name] = True if _type is str else _type
        cls.__convert_fields__ = convert_fields
        names = getattr(cls, "__names__", None)
        for base in cls.__mro__:
            if parent_names := getattr(base, "__names__", None):
                if names is None:
                    names = parent_names
                else:
                    names = names + parent_names
        unpack_names = set(names if names is not None else annotations.keys())
        for name in convert_fields:
            if name not in unpack_names:
                convert_fields[name] = False
        cls.__element_type__ = cls.__name__.lower()

    @classmethod
    def unpack(cls, attrs: dict[str, Any]):
        convert_fields = cls.__convert_fields__
        args = {}
        extra_args = {k: v for k, v in attrs.items() if k not in convert_fields}
        keys = set(convert_fields.keys()) & set(attrs.keys())
        for k in keys:
            v = attrs[k]
            convert = convert_fields[k]
            if convert is False:
                extra_args[k] = v
                continue
            if convert is not True:
                v = convert(v)
            args[k] = v
        obj = cls(**args)  # type: ignore
        obj._extra_attrs = extra_args
        return obj

    @property
    def children(self) -> list["Element"]:
        return self._children

    @property
    def tag(self) -> str:
        return self.__element_type__

    def attributes(self) -> str:
        def _attr(key: str, value: Any):
            if value is None:
                return ""
            key = convert_case(key, "-")
            if value is True:
                return f" {key}"
            if value is False:
                return f" no-{key}"
            return f' {key}="{escape(str(value), True)}"'

        return "".join([_attr(k, object.__getattribute__(self, k)) for k in self.__convert_fields__]) + (
            "".join([_attr(k, v) for k, v in self._extra_attrs.items()]) if self._extra_attrs else ""
        )

    def dumps(self, strip: bool = False) -> str:
        inner = "".join(c.dumps(strip) for c in self._children)
        if strip:
            return inner
        attrs = self.attributes()
        if not self._children:
            return f"<{self.tag}{attrs}/>"
        return f"<{self.tag}{attrs}>{inner}</{self.tag}>"

    def __str__(self) -> str:
        return self.dumps()

    def __repr__(self) -> str:
        elem = f"{self.__class__.__name__}(" + ", ".join(f"{k}={v!r}" for k, v in self._attrs.items())
        if self._children:
            elem += ", [" + ", ".join(repr(i) for i in self._children) + "]"
        return elem + ")"

    def __call__(self, *content: "str | Element"):
        self._children.extend(Text(i) if isinstance(i, str) else i for i in content)
        self.__post_call__()
        return self

    def __post_call__(self): ...

    def __getitem__(self, key: str) -> Any:
        return self._attrs[key]

    def raw(self) -> RawElement:
        return RawElement(self.tag, self._attrs, [c.raw() for c in self._children])


@dataclass(repr=False, slots=True)
class Text(Element):
    """一段纯文本。"""

    text: str

    @classmethod
    def unpack(cls, attrs: dict[str, Any]):
        obj = cls(attrs["text"])
        return obj

    @override
    def dumps(self, strip: bool = False) -> str:
        return self.text if strip else escape(self.text)


@dataclass(repr=False, slots=True)
class At(Element):
    """<at> 元素用于提及某个或某些用户。"""

    id: str | None = None
    name: str | None = None
    role: str | None = None
    type: str | None = None

    @classmethod
    def unpack(cls, attrs: dict[str, Any]):
        obj = cls(attrs.get("id"), attrs.get("name"), attrs.get("role"), attrs.get("type"))
        obj._extra_attrs = {k: v for k, v in attrs.items() if k not in {"id", "name", "role", "type"}}
        return obj

    @staticmethod
    def role_(
        role: str,
        name: str | None = None,
    ) -> "At":
        return At(role=role, name=name)

    @staticmethod
    def all(here: bool = False) -> "At":
        return At(type="here" if here else "all")


@dataclass(repr=False, slots=True)
class Emoji(Element):
    """<emoji> 元素用于表示一个表情。"""

    id: str
    name: str | None = None

    @classmethod
    def unpack(cls, attrs: dict[str, Any]):
        obj = cls(attrs["id"], attrs.get("name"))
        obj._extra_attrs = {k: v for k, v in attrs.items() if k not in {"id", "name"}}
        return obj

    def to_model(self):
        from .model import EmojiObject

        return EmojiObject(self.id, self.name)


@dataclass(repr=False, slots=True)
class Sharp(Element):
    """<sharp> 元素用于提及某个频道。"""

    id: str
    name: str | None = None

    @classmethod
    def unpack(cls, attrs: dict[str, Any]):
        obj = cls(attrs["id"], attrs.get("name"))
        obj._extra_attrs = {k: v for k, v in attrs.items() if k not in {"id", "name"}}
        return obj


@dataclass(repr=False, slots=True)
class Link(Element):
    """<a> 元素用于显示一个链接。"""

    href: str

    @classmethod
    def unpack(cls, attrs: dict[str, Any]):
        obj = cls(attrs["href"])
        obj._extra_attrs = {k: v for k, v in attrs.items() if k != "href"}
        return obj

    def __post_call__(self):
        if not self._children:
            return
        if len(self._children) == 1 and isinstance(self._children[0], Text):
            return
        raise ValueError("Link can only have one Text child")

    @property
    @override
    def tag(self) -> str:
        return "a"

    @property
    def url(self) -> str:
        return self.href

    @property
    def children(self) -> list[Text]:  # pyrefly: ignore
        return [c for c in self._children if isinstance(c, Text)]


@dataclass(repr=False, slots=True)
class Resource(Element):
    src: str
    title: str | None = None
    cache: bool | None = None
    timeout: int | None = None

    __names__ = ("src", "title")

    @classmethod
    def of(
        cls: type[Self],
        url: str | None = None,
        path: str | Path | None = None,
        raw: bytes | BytesIO | None = None,
        mime: str | None = None,
        name: str | None = None,
        width: int | None = None,
        height: int | None = None,
        duration: float | None = None,
        poster: str | None = None,
        cache: bool | None = None,
        timeout: int | None = None,
        *,
        extra: dict[str, Any] | None = None,
    ) -> Self:
        data: dict[str, Any] = {}
        if url is not None:
            data |= {"src": url}
        elif path:
            data |= {"src": Path(path).resolve().as_uri()}
        elif raw:
            bd = raw.getvalue() if isinstance(raw, BytesIO) else raw
            if mime is None:
                info = get(bd)
                if info.mimes:
                    mime = info.mimes[0]
                else:
                    raise ValueError("Cannot detect mime type, please specify it")
            data |= {"src": f"data:{mime};base64,{b64encode(bd).decode('utf-8')}"}
        else:
            raise ValueError(f"{cls} need at least one of url, path and raw")
        if name is not None:
            data["title"] = name
        if width is not None and cls in (Image, Video):
            data["width"] = width
        if height is not None and cls in (Image, Video):
            data["height"] = height
        if duration is not None and cls in (Audio, Video):
            data["duration"] = duration
        if poster is not None and cls in (Video, Audio, File):
            data["poster"] = poster
        if cache is not None:
            data["cache"] = cache
        if timeout is not None:
            data["timeout"] = timeout
        if extra:
            data |= extra
        return cls.unpack(data)


@dataclass(repr=False, slots=True)
class Image(Resource):
    """<img> 元素用于表示图片。"""

    width: int | None = None
    height: int | None = None

    __names__ = ("width", "height")

    @property
    @override
    def tag(self) -> str:
        return "img"


@dataclass(repr=False, slots=True)
class Audio(Resource):
    """<audio> 元素用于表示语音。"""

    duration: float | None = None
    poster: str | None = None

    __names__ = ("duration", "poster")


@dataclass(repr=False, slots=True)
class Video(Resource):
    """<video> 元素用于表示视频。"""

    width: int | None = None
    height: int | None = None
    duration: float | None = None
    poster: str | None = None

    __names__ = ("width", "height", "duration", "poster")


@dataclass(repr=False, slots=True)
class File(Resource):
    """<file> 元素用于表示文件。"""

    poster: str | None = None

    __names__ = ("poster",)


@dataclass(init=False, repr=False, slots=True)
class Style(Element):
    """样式元素的基类。"""

    __names__ = ()

    @classmethod
    def unpack(cls, attrs: dict[str, Any]):
        obj = cls()
        obj._extra_attrs = attrs
        return obj

    def __init__(self, *text: "str | Text | Style"):
        self._extra_attrs = {}
        self._children = []
        self.__call__(*text)


@dataclass(init=False, repr=False, slots=True)
class Bold(Style):
    """<b> 或 <strong> 元素用于将其中的内容以粗体显示。"""

    @property
    @override
    def tag(self) -> str:
        return "b"


@dataclass(init=False, repr=False, slots=True)
class Italic(Style):
    """<i> 或 <em> 元素用于将其中的内容以斜体显示。"""

    @property
    @override
    def tag(self) -> str:
        return "i"


@dataclass(init=False, repr=False, slots=True)
class Underline(Style):
    """<u> 或 <ins> 元素用于为其中的内容附加下划线。"""

    @property
    @override
    def tag(self) -> str:
        return "u"


@dataclass(init=False, repr=False, slots=True)
class Strikethrough(Style):
    """<s> 或 <del> 元素用于为其中的内容附加删除线。"""

    @property
    @override
    def tag(self) -> str:
        return "s"


@dataclass(init=False, repr=False, slots=True)
class Spoiler(Style):
    """<spl> 元素用于将其中的内容标记为剧透 (默认会被隐藏，点击后才显示)。"""

    @property
    @override
    def tag(self) -> str:
        return "spl"


@dataclass(init=False, repr=False, slots=True)
class Code(Style):
    """<code> 元素用于将其中的内容以等宽字体显示 (通常还会有特定的背景色)。"""

    @property
    @override
    def tag(self) -> str:
        return "code"


@dataclass(init=False, repr=False, slots=True)
class Superscript(Style):
    """<sup> 元素用于将其中的内容以上标显示。"""

    @property
    @override
    def tag(self) -> str:
        return "sup"


@dataclass(init=False, repr=False, slots=True)
class Subscript(Style):
    """<sub> 元素用于将其中的内容以下标显示。"""

    @property
    @override
    def tag(self) -> str:
        return "sub"


@dataclass(init=False, repr=False, slots=True)
class Br(Style):
    """<br> 元素表示一个独立的换行。"""

    @override
    def __post_call__(self):
        if self._children:
            raise ValueError("Br cannot have children")

    @property
    @override
    def tag(self) -> str:
        return "br"


@dataclass(init=False, repr=False, slots=True)
class Paragraph(Style):
    """<p> 元素表示一个段落。在渲染时，它与相邻的元素之间会确保有一个换行。"""

    @property
    @override
    def tag(self) -> str:
        return "p"


@dataclass(init=False, repr=False, slots=True)
class Blockquote(Style):
    """<blockquote> 元素表示块引用"""

    @property
    @override
    def tag(self) -> str:
        return "blockquote"


@dataclass(init=False, repr=False, slots=True)
class Message(Element):
    """<message> 元素的基本用法是表示一条消息。

    子元素对应于消息的内容。如果其没有子元素，则消息不会被发送。
    """

    id: str | None
    forward: bool | None

    @classmethod
    def unpack(cls, attrs: dict[str, Any]):
        obj = cls(attrs.get("id"), conv_bool(attrs.get("forward")))
        obj._extra_attrs = {k: v for k, v in attrs.items() if k not in {"id", "forward"}}
        return obj

    def __init__(
        self,
        id: str | None = None,
        forward: bool | None = None,
        content: Sequence[str | Element] | None = None,
    ):
        self._extra_attrs = {}
        self._children = []
        self.id = id
        self.forward = forward
        self.__call__(*content or [])


@dataclass(init=False, repr=False, slots=True)
class Quote(Message):
    """<quote> 元素用于表示对消息引用。

    它的子元素会被渲染为引用的内容。
    """

    pass


@dataclass(repr=False, slots=True)
class Author(Element):
    """<author> 元素用于表示消息的作者。它的子元素会被渲染为作者的名字。"""

    id: str | None
    name: str | None = None
    avatar: str | None = None

    @classmethod
    def unpack(cls, attrs: dict[str, Any]):
        obj = cls(attrs.get("id"), attrs.get("name"), attrs.get("avatar"))
        obj._extra_attrs = {k: v for k, v in attrs.items() if k not in {"id", "name", "avatar"}}
        return obj


@dataclass(repr=False, slots=True)
class Button(Element):
    """<button> 元素用于表示一个按钮。它的子元素会被渲染为按钮的文本。"""

    type: str
    id: str | None = None
    href: str | None = None
    text: str | None = None
    theme: str | None = None

    @classmethod
    def unpack(cls, attrs: dict[str, Any]):
        obj = cls(attrs["type"], attrs.get("id"), attrs.get("href"), attrs.get("text"), attrs.get("theme"))
        obj._extra_attrs = {k: v for k, v in attrs.items() if k not in {"type", "id", "href", "text", "theme"}}
        return obj

    @classmethod
    def action(cls, button_id: str, theme: str | None = None):
        return Button("action", id=button_id, theme=theme)

    @classmethod
    def link(cls, url: str, theme: str | None = None):
        return Button("link", href=url, theme=theme)

    @classmethod
    def input(cls, text: str, theme: str | None = None):
        return Button("input", text=text, theme=theme)

    def attributes(self) -> str:
        attr = [f' type="{escape(self.type)}"']
        if self.type == "action":
            attr.append(escape(f' id="{self.id}"'))
        if self.type == "link":
            attr.append(escape(f' href="{self.href}"'))
        if self.type == "input":
            attr.append(escape(f' text="{self.text}"'))
        if self.theme:
            attr.append(escape(f' theme="{self.theme}"'))
        return "".join(attr)

    @override
    def __post_call__(self):
        if not self._children:
            return
        if len(self._children) == 1 and isinstance(self._children[0], Text):
            return
        raise ValueError("Button can only have one Text child")


@dataclass(init=False, repr=False, slots=True)
class Custom(Element):
    """自定义元素用于构造标准元素以外的元素"""

    _type: str

    __names__ = ()

    def __init__(
        self,
        type: str,
        attrs: dict[str, Any] | None = None,
        children: Sequence[str | Element] | None = None,
    ):
        self._type = type
        self._extra_attrs = attrs or {}
        self._children = [Text(i) if isinstance(i, str) else i for i in (children or [])]

    @property
    @override
    def tag(self) -> str:
        return self._type

    def __repr__(self) -> str:
        elem = (
            f"{self.__class__.__name__}({self._type!r}"
            + ", {"
            + ", ".join(f"{k!r}: {v!r}" for k, v in self._extra_attrs.items())
            + "}"
        )
        if self._children:
            elem += ", [" + ", ".join(repr(i) for i in self._children) + "]"
        return elem + ")"


@dataclass(repr=False, slots=True)
class Raw(Element):
    """Raw 元素表示原始文本"""

    content: str

    __names__ = ()

    @override
    def dumps(self, strip: bool = False):
        return self.content

    def raw(self) -> RawElement:
        return RawElement("", {}, *parse(self.content))


if sys.version_info >= (3, 13):

    def _build_init(cls, params: list[str], lines: list[str], locals_: dict[str, Any]):
        for i, line in enumerate(lines):
            if not line.startswith("  "):
                lines[i] = "  " + line
        func_builder = dataclasses._FuncBuilder(globals())
        func_builder.add_fn("__init__", params, lines, locals=locals_, return_type=None)
        func_builder.add_fns_to_class(cls)

else:

    def _build_init(cls, params: list[str], lines: list[str], locals_: dict[str, Any]):
        fn = dataclasses._create_fn(  # type: ignore
            "__init__", params, lines, locals=locals_, globals=globals(), return_type=None
        )
        fn.__qualname__ = f"{cls.__qualname__}.{fn.__name__}"
        cls.__init__ = fn


def _hook_init(cls):
    all_init_fields = [
        f
        for f in cls.__dataclass_fields__.values()  # type: ignore
        if f._field_type in (dataclasses._FIELD, dataclasses._FIELD_INITVAR)  # type: ignore
    ]
    std_init_fields, _ = dataclasses._fields_in_init_order(all_init_fields)  # type: ignore
    if not std_init_fields or not cls.__dataclass_params__.init:  # type: ignore
        return
    self_name = "__dataclass_self__" if "self" in cls.__dataclass_fields__ else "self"
    locals = {f"_type_{f.name}": f.type for f in all_init_fields}
    locals.update({f"__dataclass_type_{f.name}__": f.type for f in all_init_fields})
    locals.update(
        {
            "MISSING": MISSING,
            "_HAS_DEFAULT_FACTORY": dataclasses._HAS_DEFAULT_FACTORY,  # type: ignore
            "__dataclass_builtins_object__": object,
        }
    )
    body_lines = ["self._children=[]", "self._extra_attrs={}"]
    for f in all_init_fields[2:]:
        line = dataclasses._field_init(f, False, locals, self_name, True)  # type: ignore
        if line:
            body_lines.append(line)
    _init_params = [dataclasses._init_param(f) for f in std_init_fields]  # type: ignore
    _build_init(cls, [self_name] + _init_params, body_lines, locals)


def register_element(cls: type[TE], tag: str | None = None) -> type[TE]:
    """注册一个自定义元素类，使其可以被 `transform` 函数识别。

    该类必须继承自 `Element`; 必要时还需要定义 `__names__` 类变量以指定可接受的属性名。
    """
    if not issubclass(cls, Element):
        raise TypeError("cls must be a subclass of Element")
    ELEMENT_TYPE_MAP[tag or cls.__name__.lower()] = cls
    _hook_init(cls)
    return cls


COMMON_TYPE_MAP = {
    "text": Text,
    "at": At,
    "emoji": Emoji,
    "sharp": Sharp,
    "img": Image,
    "image": Image,
    "audio": Audio,
    "video": Video,
    "file": File,
    "author": Author,
    "button": Button,
    "a": Link,
    "link": Link,
    "message": Message,
    "quote": Quote,
}

STYLE_TYPE_MAP = {
    "b": Bold,
    "strong": Bold,
    "bold": Bold,
    "i": Italic,
    "em": Italic,
    "italic": Italic,
    "u": Underline,
    "ins": Underline,
    "underline": Underline,
    "s": Strikethrough,
    "del": Strikethrough,
    "strike": Strikethrough,
    "strikethrough": Strikethrough,
    "spl": Spoiler,
    "spoiler": Spoiler,
    "code": Code,
    "sup": Superscript,
    "superscript": Superscript,
    "sub": Subscript,
    "subscript": Subscript,
    "p": Paragraph,
    "paragraph": Paragraph,
    "blockquote": Blockquote,
}

ELEMENT_TYPE_MAP = {**COMMON_TYPE_MAP, **STYLE_TYPE_MAP}


def transform(elements: list[RawElement]) -> list[Element]:
    msg: list[Element] = []
    for elem in elements:
        tag = elem.tag()
        if tag in ELEMENT_TYPE_MAP:
            seg = ELEMENT_TYPE_MAP[tag].unpack(elem.attrs)
            if elem.children:
                seg(*transform(elem.children))
            msg.append(seg)
        elif tag in ("br", "newline"):
            msg.append(Br())
        else:
            custom = Custom(tag, elem.attrs)
            if elem.children:
                custom(*transform(elem.children))
            msg.append(custom)
    return msg


@overload
def select(elements: Element | list[Element], query: type[TE]) -> list[TE]: ...


@overload
def select(elements: Element | list[Element], query: str) -> list[Element]: ...


def select(elements: Element | list[Element], query: type[TE] | str):
    if not elements:
        return []
    if isinstance(elements, Element):
        elements = [elements]
    if isinstance(query, str):
        return transform(select_raw("".join(map(str, elements)), query))
    if query is Element:
        return elements
    results = []
    for elem in elements:
        if isinstance(elem, query):
            results.append(elem)
        if elem.children:
            results.extend(select(elem.children, query))
    return results


@final
class _E:
    def __init__(self):
        self.text = Text
        self.at = At
        self.at_role = At.role_
        self.at_all = At.all
        self.emoji = Emoji
        self.sharp = Sharp
        self.link = Link
        self.image = Image.of
        self.audio = Audio.of
        self.video = Video.of
        self.file = File.of
        self.resource = Resource
        self.bold = Bold
        self.italic = Italic
        self.underline = Underline
        self.strikethrough = Strikethrough
        self.spoiler = Spoiler
        self.code = Code
        self.sup = Superscript
        self.sub = Subscript
        self.br = Br
        self.paragraph = Paragraph
        self.message = Message
        self.quote = Quote
        self.author = Author
        self.raw = Raw
        self.button = Button
        self.action_button = Button.action
        self.link_button = Button.link
        self.input_button = Button.input
        self.blockquote = Blockquote
        self.select = select

    def __call__(self, elem: str, context: dict | None = None) -> Custom:
        """创建一个自定义元素"""
        e = parse(elem, context)[0]
        return Custom(e.type, e.attrs, transform(e.children))


E: Final = _E()


def _gen_subclass(cls: type):
    for scls in cls.__subclasses__():
        yield scls
        yield from _gen_subclass(scls)


for elem_cls in _gen_subclass(Element):
    _hook_init(elem_cls)
