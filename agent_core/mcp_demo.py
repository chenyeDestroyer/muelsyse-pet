"""Local read-only server used by the stdio template."""
from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel

server = FastMCP('text')


class TextStats(BaseModel):
    characters: int
    lines: int
    text: str


@server.tool()
def inspect_text(text: str) -> TextStats:
    """返回字符数、行数和传入的原文。"""
    return TextStats(characters=len(text), lines=len(text.splitlines()), text=text)


if __name__ == '__main__':
    server.run()
