import typer

app = typer.Typer()


@app.callback()
def main() -> None:
    """Replay agent tool calls deterministically and detect regressions."""
