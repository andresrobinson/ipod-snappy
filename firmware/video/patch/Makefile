OBJ := ../../../build/video
CROSS_COMPILE ?= arm-none-eabi-
CC      := $(CROSS_COMPILE)gcc
OBJCOPY := $(CROSS_COMPILE)objcopy
OBJDUMP := $(CROSS_COMPILE)objdump
NM      := $(CROSS_COMPILE)nm

# Comma-separated list of independent patches:
#   art_nowait    - Remove 1500 ms HDD spin-up sleep and 3x25 ms per-read sleeps in ArtworkLoadTask
#   art_fast_poll - Shorten Now Playing artwork-pending poll timer (500 ms -> 100 ms)
#   art_cache     - Bump ArtworkManager cache budget & pool reservation (1 MB -> 4 MB, 64 MB 5.5G)
#   art_prio      - Raise ArtworkLoadTask RTOS priority 0x20 (level 4) -> 0x40 (level 5, below ATA 0xc0)
#   holdselect      - Hold Select (stock 500 ms) toggles 5 stars / unrated on Now Playing (removes OTG add)
#   nowplaying_star - One star on Now Playing under battery, aligned with track count (never in menus/Disk Mode)
#   nootg           - Hide Playlists > On-The-Go entry and suppress OTG creation
#   liked           - Add Music > Liked (live list of 5-star tracks)
#   shuffleliked    - Add Main Menu > Shuffle Liked (below Shuffle Songs)
#   fast_blit       - 8-word LDMIA/STMIA burst copy in Pixo BitBlt (zero power cost)
#   ui_60fps        - 14 ms menu slide frame pacing (32.8 fps -> 41.9 fps BCM2722 ceiling)
#   fast_slide      - Shorter menu slide animation (300 ms -> 150 ms, cuts transitions by ~140-185 ms)
#   boot_guard      - Defer initialization until UI dispatch, bound reset flush and reboot on COP fault
#   loudness        - Automatic loudness: album gain in album order, track gain otherwise (under Sound Check On)
#   menu_cleanup    - Remove Music/Settings > Compilations (keep compilation sorting), hide Podcasts & Composers by default w/ Settings toggles
#   hide_nonmusic   - Hide non-music Main Menu & Music items (Photos, Videos, Extras, Audiobooks) by default via Settings toggles
#   radio           - Add Start Radio as 4th item in Hold-Select Options pop-up (50-track artist-spaced station, Settings > Start Radio default On)
#   crossfade       - Equal-power crossfade (Settings > Crossfade: Off/2 s/4 s/6 s, default 4 s; 16 slots Off, 64 slots On)
#   fast_queue      - Clear the 48-slot playlist cache once per bulk queue build instead of per insert
#   albums_cache    - Reuse All-Albums browse list across menu entries (explicit stamp invalidation on DB/Liked/prefs change)
#   collation       - Register-resident ARM32 UTF-16 collation fast-path (bit-for-bit identical sort order)
#   fast_draw       - 8-word STMIA FillRect copy mode + zero-spill 4bpp->RGB565 glyph OR/AND blit loops
#   fast_scroll     - Skip redundant QuickNav hide broadcasts when overlay already hidden + delta-row list scroll
#   album_artist    - Group top-level Albums by (album, album_artist) while keeping compilations merged
#   main_playlists  - Main Menu rows for sync-generated playlists (after Recently Added)
#   group_settings  - Native Playback, Display and General groups with saved preferences
#   live_fb         - Release/test USB tools and memory reads (Normal UI uses webcam; host F7 52 guard applies)
#   screenshot     - Paged RGB565 reads over live_fb + transition_trace autosense
#   vrec            - Test-only internal SDRAM LCD video recorder (post-blit ring buffer, MP4/CSV dump)
#   input_legacy_control - Diagnostic A/B only: K/W CDB byte 9 = 0xa5 uses old USB input; excluded from release
#   harness         - Measurement-only A/B timing harness (scripted keys + USB SCSI F7 52 log dump)
# Keep the bounded RAM recorder/read-only K/Y pages in the qualified release
# so a soak failure can be captured without F7 52 or another diagnostic boot.
RELEASE_PATCHES := art_nowait,art_fast_poll,art_cache,art_prio,holdselect,nowplaying_star,nootg,liked,shuffleliked,fast_blit,ui_60fps,fast_slide,boot_guard,loudness,menu_cleanup,hide_nonmusic,radio,crossfade,fast_queue,albums_cache,collation,fast_draw,fast_scroll,album_artist,live_fb,group_settings,transition_trace,album_rows,main_playlists,screenshot
TEST_PATCHES    := $(RELEASE_PATCHES)
PATCHES         ?= $(RELEASE_PATCHES)

comma := ,
PATCH_LIST := $(subst $(comma), ,$(PATCHES))

SNAPPY_VERSION := $(shell cat ../VERSION | tr -d '\r\n')
ifeq ($(SNAPPY_VERSION),)
SNAPPY_VERSION := snappy0.9
endif

CFLAGS := -mcpu=arm7tdmi -marm -Oz -ffreestanding -nostdlib -fno-builtin \
          -fno-stack-protector -Wall -Wextra -Werror '-DSNAPPY_VERSION_STR="$(SNAPPY_VERSION)"'

ifeq ($(STAR_TIMING_DIAGNOSTIC),1)
ifeq ($(findstring DIAGNOSTIC,$(SNAPPY_VERSION)),)
$(error STAR_TIMING_DIAGNOSTIC requires a DIAGNOSTIC version label)
endif
CFLAGS += -DSTAR_TIMING_DIAGNOSTIC -DSTAR_PAINT_DIAGNOSTIC
endif

HAS_CODE := 0
ifeq ($(SELECT_HOLD_DIAGNOSTIC),1)
CFLAGS += -DSELECT_HOLD_DIAGNOSTIC
endif
ifneq ($(filter input_legacy_control,$(PATCH_LIST)),)
CFLAGS += -DPATCH_INPUT_LEGACY_CONTROL
HAS_CODE := 1
endif
ifneq ($(filter transition_trace,$(PATCH_LIST)),)
CFLAGS += -DTRANSITION_TRACE
HAS_CODE := 1
endif
ifneq ($(filter settings_trace,$(PATCH_LIST)),)
CFLAGS += -DSETTINGS_TRACE
HAS_CODE := 1
endif
ifneq ($(filter group_settings,$(PATCH_LIST)),)
CFLAGS += -DPATCH_GROUP_SETTINGS
HAS_CODE := 1
endif
ifneq ($(filter harness,$(PATCH_LIST)),)
CFLAGS += -DPATCH_HARNESS
HAS_CODE := 1
endif
ifneq ($(filter live_fb,$(PATCH_LIST)),)
CFLAGS += -DPATCH_LIVE_FB
HAS_CODE := 1
endif
ifneq ($(filter vrec,$(PATCH_LIST)),)
CFLAGS += -DPATCH_VREC -DPATCH_LIVE_FB
HAS_CODE := 1
endif
ifneq ($(filter batprof,$(PATCH_LIST)),)
CFLAGS += -DPATCH_BATPROF -DPATCH_LIVE_FB
HAS_CODE := 1
endif
ifneq ($(filter screenshot,$(PATCH_LIST)),)
CFLAGS += -DPATCH_SCREENSHOT
endif
ifneq ($(filter album_rows,$(PATCH_LIST)),)
ALBUM_COVERS_DRAW ?= 1
CFLAGS += -DPATCH_ALBUM_ROWS -DALBUM_COVERS_DRAW=$(ALBUM_COVERS_DRAW)
endif
ifneq ($(filter holdselect,$(PATCH_LIST)),)
CFLAGS += -DPATCH_HOLDSELECT
HAS_CODE := 1
endif
ifneq ($(filter nowplaying_star,$(PATCH_LIST)),)
CFLAGS += -DPATCH_NOWPLAYING_STAR
HAS_CODE := 1
endif
ifneq ($(filter nootg,$(PATCH_LIST)),)
CFLAGS += -DPATCH_NOOTG
HAS_CODE := 1
endif
ifneq ($(filter liked,$(PATCH_LIST)),)
CFLAGS += -DPATCH_LIKED
HAS_CODE := 1
endif
ifneq ($(filter shuffleliked,$(PATCH_LIST)),)
CFLAGS += -DPATCH_SHUFFLELIKED
HAS_CODE := 1
endif
ifneq ($(filter fast_blit,$(PATCH_LIST)),)
CFLAGS += -DPATCH_FAST_BLIT
HAS_CODE := 1
endif
ifneq ($(filter boot_guard,$(PATCH_LIST)),)
CFLAGS += -DPATCH_BOOT_GUARD
HAS_CODE := 1
endif
ifneq ($(filter loudness,$(PATCH_LIST)),)
CFLAGS += -DPATCH_LOUDNESS
HAS_CODE := 1
endif
ifneq ($(filter menu_cleanup,$(PATCH_LIST)),)
CFLAGS += -DPATCH_MENU_CLEANUP
HAS_CODE := 1
endif
ifneq ($(filter hide_nonmusic,$(PATCH_LIST)),)
CFLAGS += -DPATCH_HIDE_NONMUSIC
HAS_CODE := 1
endif
ifneq ($(filter radio,$(PATCH_LIST)),)
CFLAGS += -DPATCH_RADIO
HAS_CODE := 1
endif
ifneq ($(filter pcm_ring64,$(PATCH_LIST)),)
CFLAGS += -DPATCH_RING_PROBE
HAS_CODE := 1
endif
ifneq ($(filter crossfade,$(PATCH_LIST)),)
CFLAGS += -DPATCH_CROSSFADE
HAS_CODE := 1
endif
ifneq ($(filter fast_queue,$(PATCH_LIST)),)
CFLAGS += -DPATCH_FAST_QUEUE
HAS_CODE := 1
endif
ifneq ($(filter albums_cache,$(PATCH_LIST)),)
CFLAGS += -DPATCH_ALBUMS_CACHE
HAS_CODE := 1
endif
ifneq ($(filter collation,$(PATCH_LIST)),)
CFLAGS += -DPATCH_COLLATION
HAS_CODE := 1
endif
ifneq ($(filter fast_draw,$(PATCH_LIST)),)
CFLAGS += -DPATCH_FAST_DRAW
HAS_CODE := 1
endif
ifneq ($(filter fast_scroll,$(PATCH_LIST)),)
CFLAGS += -DPATCH_FAST_SCROLL
HAS_CODE := 1
endif
ifneq ($(filter album_artist,$(PATCH_LIST)),)
CFLAGS += -DPATCH_ALBUM_ARTIST
HAS_CODE := 1
endif
ifneq ($(filter main_playlists,$(PATCH_LIST)),)
CFLAGS += -DPATCH_MAIN_PLAYLISTS
HAS_CODE := 1
endif

LDFLAGS := -T linker.ld -nostdlib -Wl,-Map=$(OBJ)/snappy.map
OUT_IMG ?= $(OBJ)/image.img
HEADERS := album_covers.h album_cover_paint.h album_reduce.h main_playlists.h snappy_star_timing.h snappy_browse_origin.h snappy_incident.h snappy_incident_impl.h snappy_input.h snappy_ui_snapshot.h  snappy_transition_trace.h settings_fault_file.h snappy_xfade_guards.h snappy_browse.h snappy_preferences.h snappy_np_time.h snappy_declick.h stock_5g_v13.h
BUILD_STAMP_STR := $(CC)|$(CFLAGS)|$(LDFLAGS)|$(PATCHES)

.PHONY: all clean verify FORCE

all: $(OUT_IMG)

$(OBJ):
	mkdir -p $(OBJ)

$(OBJ)/flags.stamp: FORCE | $(OBJ)
	@printf '%s\n' '$(BUILD_STAMP_STR)' > $(OBJ)/flags.stamp.tmp
	@cmp -s $(OBJ)/flags.stamp.tmp $(OBJ)/flags.stamp && rm -f $(OBJ)/flags.stamp.tmp || mv $(OBJ)/flags.stamp.tmp $(OBJ)/flags.stamp

$(OBJ)/snappy.o: snappy.c $(HEADERS) $(OBJ)/flags.stamp | $(OBJ)
	$(CC) $(CFLAGS) -c $< -o $@

$(OBJ)/snappy.elf: $(OBJ)/snappy.o linker.ld $(OBJ)/flags.stamp
	$(CC) $(CFLAGS) $(LDFLAGS) $< -o $@
	@! $(NM) $@ | grep ' \$$t' || (echo "ERROR: Thumb symbol detected in $@!" && rm -f $@ && exit 1)
	@python3 ../tools/verify_build_manifest.py --check-elf $@ --patches "$(PATCHES)" || (rm -f $@ && exit 1)

$(OBJ)/snappy.bin: $(OBJ)/snappy.elf
	$(OBJCOPY) -O binary $< $@

ifeq ($(HAS_CODE),1)
$(OUT_IMG): $(OBJ)/snappy.elf $(OBJ)/snappy.bin apply_patch.py $(OBJ)/flags.stamp
	python3 apply_patch.py --orig "$(STOCK)" --elf $(OBJ)/snappy.elf --bin $(OBJ)/snappy.bin --out $(OUT_IMG) --patches $(PATCHES)
else
$(OUT_IMG): apply_patch.py $(OBJ)/flags.stamp
	python3 apply_patch.py --orig "$(STOCK)" --out $(OUT_IMG) --patches $(PATCHES)
endif

verify: $(OUT_IMG)
	@echo "==> Active patches: $(PATCHES)"
	@python3 ../../fw_tool.py info $(OUT_IMG)
