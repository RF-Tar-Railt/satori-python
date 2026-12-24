from satori.element import At, Link, Sharp, Text, transform
from satori.element import Image, Video
from satori.element import Bold, Italic, Paragraph, Underline
from satori.element import Author, Message
from satori.element import E
from satori.element import register_element
from satori.element import Element
from satori.parser import parse

from dataclasses import dataclass
import time

start = time.perf_counter_ns()

print(transform(parse('<at id="12345" name="abcd-def"/> foobar <a href="www.baidu.com">baidu</a>')))

a = Text("1234<foo>")
role = At.role_("admin")
chl = Sharp("abcd")
link = Link("www.baidu.com")
link1 = Link("github.com/RF-Tar-Railt/satori-python")("satori-python")
print(a)
print(role)
print(chl)
print(link)
print(link1)


image = Image.of(url="https://example.com/image.png", name="image.png")
print(image)
image1 = Image.of(raw=b"\x89PNG\r\n\x1a\n...", name="image.png")
print(image1)
print(
    repr(Video.unpack(
        {
            "src": "https://example.com/video.mp4",
            "title": "video.mp4",
            "width": "123",
            "height": "456",
            "poster": "https://example.com/poster.png",
        }
    ))
)


text = Bold("hello", Italic("world,"), Underline()("Satori!"), Paragraph("This is a paragraph."))
print(text)


message = Message(forward=True)(
    Message(id="123456789"),
    Message(id="987654321"),
    Message(content=[Author(id="123456789"), "Hello, "]),
    Message()(Author(id="123456789"), "World!"),
)
print(message)
print(transform(parse(str(message))))

end = time.perf_counter_ns()
print(f"Execution time: {end - start} ns")


print(E("<qq:passive id={ id }/>", {"id": "123456789"}))
print(repr(E("<qq:passive id={ id }/>", {"id": "123456789"})))


@dataclass(repr=False)
class QQPassive(Element):
    id: str

    @property
    def tag(self) -> str:
        return "qq:passive"


register_element(QQPassive, "qq:passive")

print(QQPassive(id="123456789"))
print(transform(parse("<qq:passive id='123456789'/>")))
