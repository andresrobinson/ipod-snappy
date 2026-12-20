# Release notes

## Documentation

- Add the [bench photo and development process](docs/setup.md). Document independent review, device audits and measured release checks.
- Allow the reviewed bench JPEG by path and digest in the privacy checker’s size rule.

## Video 0.8.11

- Close the lower edge of the Now Playing artwork frame. Keep the picture at 136 × 136 and the time controls in place.
- Include grouped Settings, album browsing, crossfade and bounded USB diagnostics.

## Classic 0.7.6

- Keep menu, playback and USB features. Return artwork, clocks, scrolling, storage waits, allocation and frame pacing to stock behavior.
- Retain the AAC tail fix and remove the 60 fps setting.

## Mini 0.5.2

The release and tools-only images are unchanged by the separate [experimental supervisor reset](docs/mini.md#supervised-fault-injection--xhng).

- Join compatible tracks without draining the audio queue. Restore the first ALAC packet.
- Add Album Artist browsing, synchronized title scrolling, faster slides and a separate tools-only build.
