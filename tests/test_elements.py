from dataclasses import dataclass

from satori.element import (
    At,
    Author,
    Bold,
    E,
    Element,
    Image,
    Italic,
    Link,
    Message,
    Paragraph,
    Sharp,
    Text,
    Underline,
    Video,
    register_element,
    transform,
)
from satori.parser import parse


def test_parse_and_transform_message_elements():
    elements = transform(parse('<at id="12345" name="abcd-def"/> foobar <a href="www.baidu.com">baidu</a>'))

    assert len(elements) == 3
    mention, text, link = elements
    assert isinstance(mention, At)
    assert mention.id == "12345"
    assert mention.name == "abcd-def"
    assert isinstance(text, Text)
    assert text.text == " foobar "
    assert isinstance(link, Link)
    assert link.href == "www.baidu.com"
    assert link.children[0].text == "baidu"


def test_element_constructors_and_resources():
    assert str(Text("1234<foo>")) == "1234&lt;foo&gt;"

    role = At.role_("admin")
    assert role.role == "admin"
    assert str(role) == '<at role="admin"/>'

    sharp = Sharp("abcd")
    assert sharp.id == "abcd"
    assert str(sharp) == '<sharp id="abcd"/>'

    link = Link("www.baidu.com")
    labeled_link = Link("github.com/RF-Tar-Railt/satori-python")("satori-python")
    assert str(link) == '<a href="www.baidu.com"/>'
    assert str(labeled_link) == '<a href="github.com/RF-Tar-Railt/satori-python">satori-python</a>'
    assert link.href == "www.baidu.com"
    assert link.children == []
    assert labeled_link.href == "github.com/RF-Tar-Railt/satori-python"
    assert labeled_link.children[0].text == "satori-python"

    image = Image.of(url="https://example.com/image.png", name="image.png")
    assert str(image) == '<img src="https://example.com/image.png" title="image.png"/>'
    assert image.src == "https://example.com/image.png"
    assert image.title == "image.png"

    raw_image = Image.of(raw=b"\x89PNG\r\n\x1a\n...", name="image.png")
    assert raw_image.src.startswith("data:image/png;base64,")
    assert raw_image.title == "image.png"

    video = Video.unpack(
        {
            "src": "https://example.com/video.mp4",
            "title": "video.mp4",
            "width": "123",
            "height": "456",
            "poster": "https://example.com/poster.png",
        }
    )
    assert (video.width, video.height) == (123, 456)
    assert video.poster == "https://example.com/poster.png"
    serialized_video = str(video)
    assert serialized_video == (
        '<video src="https://example.com/video.mp4" title="video.mp4" width="123" height="456" '
        'poster="https://example.com/poster.png"/>'
    )
    assert serialized_video.startswith("<video ")
    assert serialized_video.endswith("/>")
    for attribute in (
        'src="https://example.com/video.mp4"',
        'title="video.mp4"',
        'width="123"',
        'height="456"',
        'poster="https://example.com/poster.png"',
    ):
        assert attribute in serialized_video


def test_styles_and_message_round_trip():
    text = Bold("hello", Italic("world,"), Underline()("Satori!"), Paragraph("This is a paragraph."))
    assert str(text) == (
        "<b>hello<i>world,</i><u>Satori!</u><p>This is a paragraph.</p></b>"
    )

    message = Message(forward=True)(
        Message(id="123456789"),
        Message(id="987654321"),
        Message(content=[Author(id="123456789"), "Hello, "]),
        Message()(Author(id="123456789"), "World!"),
    )
    serialized = str(message)
    assert serialized == (
        '<message forward><message id="123456789"/><message id="987654321"/>'
        '<message><author id="123456789"/>Hello, </message>'
        '<message><author id="123456789"/>World!</message></message>'
    )
    assert message.forward is True
    assert len(message.children) == 4
    assert message.children[0].id == "123456789"  # type: ignore
    assert message.children[1].id == "987654321"  # type: ignore
    assert str(transform(parse(serialized))[0]) == serialized


def test_custom_elements_and_template_context():
    custom = E("<qq:passive id={ id }/>", {"id": "123456789"})
    assert custom.tag == "qq:passive"
    assert custom["id"] == "123456789"
    assert str(custom) == '<qq:passive id="123456789"/>'

    @dataclass(repr=False)
    class QQPassive(Element):
        id: str

        @property
        def tag(self) -> str:
            return "qq:passive"

    register_element(QQPassive, "qq:passive")
    transformed = transform(parse("<qq:passive id='123456789'/>"))
    assert len(transformed) == 1
    assert isinstance(transformed[0], QQPassive)
    assert transformed[0].id == "123456789"
    assert str(transformed[0]) == '<qq:passive id="123456789"/>'
