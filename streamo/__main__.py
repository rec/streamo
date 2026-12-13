import sys

from . import auth, daemon


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    if arguments[:1] == ['preflight']:
        from . import preflight

        return preflight.main(arguments[1:])
    if arguments[:1] == ['auth']:
        return auth.main(arguments[1:])
    if arguments[:1] == ['daemon']:
        return daemon.main(arguments[1:])
    return daemon.main(arguments, prog='streamo')


if __name__ == '__main__':
    raise SystemExit(main())
