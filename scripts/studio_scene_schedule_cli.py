"""Compatibility entrypoint for the original standalone scene operator."""
from skeleton.app.scene_schedule import _strict as _strict, main as _scene


def main(argv: list[str] | None = None) -> int:
    return _scene(argv, require_operator=False)


if __name__ == "__main__":
    raise SystemExit(main())
