"""Screen admission for Video navigation, independent of camera exposure."""
from tools.video.read_ui_snapshot import read_snapshot
UNKNOWN=0xffffffff
NATIVE_MENU_ROOTS={(0x6016,0x6017):0x434a,
                   (0x5f78,0x5f74):0x40fa,
                   (0x6018,0x6019):0x3eea,
                   (0x6387,0x5fa1):0x40b6,
                   (0x6385,0x5fa6):0x41aa,
                   (0x6382,0x5fa4):0x4162,
                   (0x6381,0x5fa2):0x410e,
                   (0x6386,0x5fa8):0x41c2,
                   (0x601c,0x601d):0x435a,
                   (0x6191,0x618f):0x44de}

def validate_snapshot(s, *, mode=None, menu=None, row=None):
    assert s['stable']==1 and s['duration_us']<50000, ('UI_SNAPSHOT_UNSTABLE',s)
    assert s['popup_flags']==0, ('UI_OVERLAY_ACTIVE',s)
    if mode is not None:
        assert s['np_mode']==mode and s['canvas_ready']==255, ('UI_NP_MODE',mode,s)
        assert s['body_bits']==(11 if mode==3 else 7), ('UI_NP_BODY_OWNERSHIP',mode,s)
        if mode in (1,2):
            assert s['scrub_visible']==(mode==2), ('UI_NP_CONTROL_OWNERSHIP',mode,s)
    if menu is not None:
        # Native composite roots differ from MMV's selected-row owner.
        # Admit only observed root/menu/controller triples, never ID ranges.
        pair=(menu,s['focus_id'])
        native_root=(pair in NATIVE_MENU_ROOTS and
                     s.get('controller_screen_id')==NATIVE_MENU_ROOTS[pair])
        assert (s['focus_id'] in (menu,0x5f6e) or native_root) and s['np_mode']==UNKNOWN, ('UI_MENU_FOCUS',menu,s)
        assert s['menu_id']==menu, ('UI_MENU_SELECTION_OWNER',menu,s)
    if row is not None:
        assert s['selected_row']==row, ('UI_MENU_ROW',row,s)
    if mode==3:
        assert s['star_drawn']==0, ('STARS_DRAWN_IN_ART',s)
        assert s['star_pixels_expected']>0 and s['star_pixels_matching']*10 < s['star_pixels_expected']*9, ('STAR_PIXELS_IN_ART',s)
    return s


def require_screen(ip, **expected):
    return validate_snapshot(read_snapshot(ip), **expected)
