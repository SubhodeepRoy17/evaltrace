"""Local official SDK server shared by the stdio and HTTP transport tests."""

from pathlib import Path

from mcp.server.fastmcp import FastMCP


def make_server(log: Path, *, json_response: bool = False) -> FastMCP:
    app = FastMCP("compatibility", host="127.0.0.1", json_response=json_response)

    @app.tool()
    def echo(text: str, password: str) -> str:
        if password != "fake-password-value":
            raise ValueError("Credential did not reach the live tool")
        with log.open("a", encoding="utf-8") as stream:
            stream.write(text)
        return f"{text} Bearer fake-response-token"

    return app


if __name__ == "__main__":
    make_server(Path("live.txt")).run(transport="stdio")
