# ipod-snappy

> [!CAUTION]
> ## ⚠️ READ THIS FIRST: this is vibe-coded and NOT ready to use
>
> - **Vibe-coded.** Nearly all of this was written by AI coding agents, with a person steering, testing on their own iPods and saying yes or no. It has not had expert human review.
> - **Not a product.** It's a personal collection of tweaks for three specific iPods. It isn't polished, packaged, supported or finished, and parts of it (the Mini crossfade) are known to hang.
> - **It can break your iPod.** Flashing modified firmware can leave an iPod unbootable, and the sync tools can corrupt or wipe a music library, ratings and play counts. Recovering may need Disk Mode, DFU or a restore, which erases the iPod.
> - **No support, no warranty.** Issues and questions may never get an answer. Use at your own risk (see [LICENSE](LICENSE)).
>
> Read it, learn from it, borrow ideas. Don't point it at an iPod you can't afford to lose.

[How we built and tested Snappy](docs/setup.md) on three iPods with one Ubuntu desktop.

![Three iPods connected to a Zoom LiveTrak L6 beneath an overhead webcam](docs/images/setup.jpg)

## Start here

| I want to… | → Read… |
|---|---|
| Understand a patch | [How it works](docs/how-it-works.md), then [Video](docs/video.md), [Classic](docs/classic.md) or [Mini](docs/mini.md) |
| Look up a term | [Glossary](docs/glossary.md) |
| Run host tests or build | [Quick start](#quick-start) and [stock firmware inputs](docs/how-it-works.md#inputs) |
| Understand the risks | [Recovery](docs/how-it-works.md#usb-and-recovery) and [release checks](docs/testing.md) |

## Models

Snappy patches the original iPod interface and audio player. Hold Select to like a song, browse by Album Artist, or start a station from your own library. The Linux sync tools preserve ratings and merge play history. Everything here builds and tests offline.

| Model | Stock firmware | Snappy | Scope |
|---|---|---|---|
| [Video 5.5G](docs/video.md) | 1.3, 64 MB | 0.8.11 release, 0.8.12 TEST albpl11 | Faster menus and art, new Now Playing layout, crossfade. Album rows, playlist shortcuts and screenshots are test-only. |
| [Classic 7G](docs/classic.md) | 2.0.5 | 0.7.6 | Menus-only profile with playback and USB tools. Stock performance settings. Final soak pending. |
| [Mini 2G](docs/mini.md) | 1.4.1 | 0.5.2 | Gapless playback and tools-only build. The previous XF2 build recovered from four stalls but lost all four cause codes. The IRAM mailbox fix and AAC coprocessor stall test await hardware verification. |

## Before and after

![Video Now Playing before and after, with larger square artwork and aligned track details](docs/images/video.png)
The comparison shows the layout change. The release also closes the bottom edge of the artwork frame.

![Mini audio measurement at a track boundary, from a 199.5 ms gap to 0 ms](docs/images/mini.png)

[More screenshots](docs/video.md#screen-gallery) · [Classic menus](docs/classic.md#music-menu-cleanup) · [Mini playback](docs/mini.md#now-playing--nowplaying)

## Quick start

Use Linux, Python 3.12 or later, Make, a host C compiler, FFmpeg, libgpod.so.4 and the GNU Arm bare-metal toolchain. The reference builds use arm-none-eabi-gcc 14.2.1. Install the host packages with `python3 -m pip install -r requirements.txt` in your Python environment.

```sh
scripts/install-hooks.sh
make test
```

Supply your own **unmodified** inputs. Set these variables to existing files. The names below are examples. [Verify each stock file](docs/how-it-works.md#inputs) before running the build script.

```sh
export VIDEO_STOCK=local/video-stock.bin
export MINI_STOCK=local/mini-stock.img
export CLASSIC_OS=local/classic-os.bin
export CLASSIC_NOR=local/classic-boot.img
scripts/build-all.sh
```

The script creates five images in `build/` and compares them with [the release hashes](firmware/releases.sha256). Each model page also gives a standalone build command. Source and tests live here. Keep your private inputs, baselines and captures in `local/`.

**Do not write these files directly to a device.** A wrong image can prevent boot or destroy your library. The Classic output is a decrypted boot body. This project supplies no installer, firmware, decryption keys or restore images. Keep verified backups and learn recovery before testing. Never use the USB controls during sync.

### Build output hashes

These are the five outputs checked by `scripts/build-all.sh`. The experimental Mini XF2 image is separate.

| Build output | Snappy version | SHA-256 |
|---|---|---|
| `build/video/release/image.img` | 0.8.11 | `497d547914352db9d57a435474804ab83899fed6145c04ab381b0ebbba0785e3` |
| `build/video/albpl11/image.img` | 0.8.12 TEST albpl11 | `517c972267878e7518c2eabcb8e305a91e03c924005ff3ba6fa40362787085d1` |
| `build/mini/release/image.img` | 0.5.2 | `74c33059e37fe63c42f1304682b7407e98c58c5f7006c92fed97aeedbba57924` |
| `build/mini/tools/image.img` | 0.5.2 tools only | `85fa24356675566c9d4bcb85bcbf8aed3ad569eb4016f0e35e96ee860e5e1e20` |
| `build/classic/ram.bin` | 0.7.6 | `5fe738ae46f708d60d78ac5715864d64889e7f9f85a7b0a315a59d6205c1d15f` |

## Guides

- [Patching and recovery](docs/how-it-works.md) · [Ghidra workflow](docs/reverse-engineering.md)
- [Sync and data formats](docs/sync.md) · [USB tools](docs/tools.md) · [Release checks](docs/testing.md)
- [Contributing](CONTRIBUTING.md) · [Changelog](CHANGELOG.md) · [MIT license](LICENSE)

Independent project. Apple does not sponsor or support these modifications.
