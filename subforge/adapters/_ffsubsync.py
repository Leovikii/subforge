from pathlib import Path

from ffsubsync.ffsubsync import make_parser, make_reference_pipe, try_sync, validate_and_transform_args


def main() -> int:
    args = validate_and_transform_args(make_parser())
    if args is None:
        return 1
    reference = make_reference_pipe(args)
    reference.fit(args.reference)
    # Silence can produce a strong correlation with the gaps between subtitles.
    if not reference.transform(args.reference).any():
        print("rejected")
        return 0
    accepted = try_sync(args, reference, {})
    if not Path(args.srtout).is_file():
        return 1
    # The upstream CLI can exit successfully after writing unshifted subtitles.
    print("accepted" if accepted else "rejected")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
