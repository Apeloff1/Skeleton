"""Compatibility entrypoint for the original standalone world operator."""
from skeleton.app.world_tools import main as _world


def main(argv: list[str] | None = None) -> int:
    return _world(argv, require_operator=False)


if __name__ == "__main__":
    raise SystemExit(main())
