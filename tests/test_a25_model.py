"""Exercise Ollama model labels in the footer of the real chat CLI."""

from footer25_fixture import Footer


def main():
    with Footer(model="local:baseline-20250514") as f:
        f.wait(lambda v: v.status == "local:baseline")

        for model, label in (
            ("local:preview-2025051x", "local:preview-2025051x"),
            ("local:release-20241022", "local:release"),
            ("local-20241022:9b", "local-20241022:9b"),
        ):
            f.send(f"/model ollama:{model}\r")
            f.wait(lambda v: v.status.strip() == f"Model: ollama:{model}")

            # Typing dismisses the notice without submitting a model request.
            f.send("x")
            f.wait(lambda v: v.status == label and "❯ x" in v.lines)
            f.send("\x7f")
            f.wait(lambda v: v.status == label and "❯ Type a message..." in v.lines)


if __name__ == "__main__":
    main()
