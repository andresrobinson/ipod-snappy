OBJ := ../../../build/mini
CROSS_COMPILE ?= arm-none-eabi-
CC      := $(CROSS_COMPILE)gcc
OBJCOPY := $(CROSS_COMPILE)objcopy
OBJDUMP := $(CROSS_COMPILE)objdump
NM      := $(CROSS_COMPILE)nm

# Comma-separated list of independent patches to include:
#   gapless      - Main patch: sample-accurate AAC gapless playback (iTunesDB pregap/samplecount)
#   nowplaying   - Minor tweak: 3rd Album line + top-right liked star on Now Playing
#   holdselect   - Hold Select (0.5s) opens Options pop-up (Like/Unlike, Browse Artist, Browse Album); Settings > Hold Select toggle
#   compilations - Browse tweak: adds Music > Compilations (reuses stock Albums browse filtered by compilation flag)
#   nootg        - Hide built-in Playlists > On-The-Go entry
#   liked        - Browse tweak: adds Music > Liked (live list of 5-star tracks, reflects Hold-Select immediately)
#   shuffleliked - Main-menu tweak: adds Shuffle Liked (shuffles only 5-star tracks)
#   loudness     - Audio feature: Automatic Album/Track Sound Check (Off / On, RAM-only at track start)
#   crossfade    - Audio feature: Optional 2s equal-power crossfade (never on continuous album joins), Settings > Crossfade
#   radio        - Hold-Select pop-up: Start Radio (on-device 50-track station from iTunesDB), Settings > Start Radio
#   fastslide    - Menu transition speed: 120ms/15ms SlideToView pacing (~2.5x faster), Settings > Fast Slide (default On)
#   live_fb      - Dev-only read-only vendor SCSI F7 52 RAM read (live USB screenshots in normal UI)
PATCHES ?= gapless,nowplaying,holdselect,compilations,nootg,liked,shuffleliked,loudness,crossfade,radio,fastslide

PATCH_LIST := $(subst $(comma), ,$(PATCHES))
comma := ,
PATCH_LIST := $(subst $(comma), ,$(PATCHES))

VERSION := $(strip $(shell cat ../VERSION))
VERSION_NUM := $(strip $(subst Snappy,,$(subst snappy,,$(VERSION))))

CFLAGS  := -mcpu=arm7tdmi -marm -Os -ffreestanding -nostdlib -fno-builtin \
           -fno-stack-protector -Wall -Wextra -Werror \
           '-DPATCH_VERSION_STR="$(VERSION)"' \
           '-DPATCH_VERSION_NUM="$(VERSION_NUM)"'
ifneq ($(filter gapless,$(PATCH_LIST)),)
CFLAGS  += -DPATCH_GAPLESS
endif
ifneq ($(filter nowplaying,$(PATCH_LIST)),)
CFLAGS  += -DPATCH_NOWPLAYING
endif
ifneq ($(filter holdselect,$(PATCH_LIST)),)
CFLAGS  += -DPATCH_HOLDSELECT
endif
ifneq ($(filter compilations,$(PATCH_LIST)),)
CFLAGS  += -DPATCH_COMPILATIONS
endif
ifneq ($(filter nootg,$(PATCH_LIST)),)
CFLAGS  += -DPATCH_NOOTG
endif
ifneq ($(filter liked,$(PATCH_LIST)),)
CFLAGS  += -DPATCH_LIKED
endif
ifneq ($(filter shuffleliked,$(PATCH_LIST)),)
CFLAGS  += -DPATCH_SHUFFLELIKED
endif
ifneq ($(filter loudness,$(PATCH_LIST)),)
CFLAGS  += -DPATCH_LOUDNESS
endif
ifneq ($(filter crossfade,$(PATCH_LIST)),)
CFLAGS  += -DPATCH_CROSSFADE
endif
ifneq ($(filter radio,$(PATCH_LIST)),)
CFLAGS  += -DPATCH_RADIO
endif
ifneq ($(filter fastslide,$(PATCH_LIST)),)
CFLAGS  += -DPATCH_FASTSLIDE
endif
ifneq ($(filter live_fb,$(PATCH_LIST)),)
CFLAGS  += -DPATCH_LIVE_FB
endif
ifneq ($(filter screendump,$(PATCH_LIST)),)
CFLAGS  += -DPATCH_SCREENDUMP
endif
ifneq ($(filter battmon,$(PATCH_LIST)),)
CFLAGS  += -DPATCH_BATTMON
endif
ifneq ($(filter usb_spin_inst,$(PATCH_LIST)),)
CFLAGS  += -DPATCH_USB_SPIN_INST
endif
ifeq ($(DEV_AUTOPLAY),1)
CFLAGS  += -DDEV_AUTOPLAY
endif
ifeq ($(OVERLAY_ID),1)
CFLAGS  += -DPATCH_OVERLAY_ID
endif
ifeq ($(B11_DIAG),1)
CFLAGS  += -DPATCH_B11_DIAG
endif
XFADE2_MODE := release
ifeq ($(XFADE2),1)
XFADE2_MODE := native
CFLAGS += -DPATCH_XFADE2 -DPATCH_XFADE2_FAILSAFE -DNDEBUG
XFADE2_LIBS := -lgcc
endif
CFLAGS  += $(EXTRA_CFLAGS)

LINKER_SCRIPT := linker.ld
ifeq ($(XFADE2),1)
LINKER_SCRIPT := linker-xfade2.ld
endif
LDFLAGS := -T $(LINKER_SCRIPT) -nostdlib -Wl,-Map=$(OBJ)/gapless.map

OUT_IMG ?= $(OBJ)/image.img

.PHONY: all clean verify FORCE

all: $(OUT_IMG)

$(OBJ):
	mkdir -p $(OBJ)

# Make variables are not file prerequisites. Keep the test/release switch from
# silently reusing an object from the other mode; preserve mtime when unchanged.
FORCE:

$(OBJ)/xfade2-mode: FORCE | $(OBJ)
	@if [ "$$(cat $@ )" != "$(XFADE2_MODE)" ]; then printf '%s\n' "$(XFADE2_MODE)" > $@; fi

$(OBJ)/gapless.o: $(OBJ)/xfade2-mode xf2_interwork.py Makefile gapless.c overlay_snapshot.inc gapless_logic.h rate_switch_test.h heap_diag9.h heap_diag10_walk.h xfade2_failsafe.h xfade2_watch.h xfade2_firmware.h xfade_audio.h xfade_policy.h xfade_logic.h xfade_gain.h xfade_sc_stock.h | $(OBJ)
ifeq ($(XFADE2),1)
	$(CC) $(CFLAGS) -S -fdump-rtl-final=$(OBJ)/calls.rtl gapless.c -o $(OBJ)/gapless.s
	python3 xf2_interwork.py $(OBJ)/gapless.s $(OBJ)/calls.rtl $(OBJ)/interwork.s
	$(CC) -mcpu=arm7tdmi -c $(OBJ)/interwork.s -o $@
else
	$(CC) $(CFLAGS) -c gapless.c -o $@
endif

$(OBJ)/gapless.elf: $(OBJ)/gapless.o $(LINKER_SCRIPT)
	$(CC) $(CFLAGS) $(LDFLAGS) $< $(XFADE2_LIBS) -o $@
ifeq ($(XFADE2),1)
	@python3 ../tools/check_xf2_link_layout.py $(OBJ)/gapless.map
endif

$(OBJ)/gapless.bin: $(OBJ)/gapless.elf
	$(OBJCOPY) -O binary $< $@

$(OUT_IMG): $(OBJ)/gapless.elf $(OBJ)/gapless.bin apply_patch.py
	python3 apply_patch.py --orig "$(STOCK)" --elf $(OBJ)/gapless.elf --bin $(OBJ)/gapless.bin --out $(OUT_IMG) --patches $(PATCHES) $(TAG_ARG)

verify: $(OUT_IMG)
	@echo "==> Active patches: $(PATCHES)"
	@echo "==> Verifying compiled patch symbols:"
	@$(NM) -n $(OBJ)/gapless.elf | grep " hook_"
	@echo "==> Verifying patched firmware checksum:"
	@python3 ../../fw_tool.py info $(OUT_IMG)

clean:
	rm -rf $(OBJ)
