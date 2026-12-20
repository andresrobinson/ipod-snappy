from pathlib import Path
from PIL import Image
import pytest
import sync_ipod as s


@pytest.mark.parametrize('size,expected', [((115,100),(100,100)), ((100,115),(100,100)), ((116,100),(116,116)), ((20,40),(40,40)), ((30,30),(30,30))])
def test_square_rule_and_source_preservation(tmp_path, size, expected):
    source = tmp_path / 'source.png'
    Image.new('RGB', size, (23,45,67)).save(source)
    before = source.read_bytes()
    target = Path(s.square_cover(str(source), str(tmp_path / 'cache')))
    assert target.parent.name == '.squared-art-v1'
    with Image.open(target) as image:
        assert image.size == expected
        assert image.getpixel((0,0)) == (23,45,67)
    assert source.read_bytes() == before
    assert s.square_cover(str(source), str(tmp_path / 'cache')) == str(target)
    Image.new('RGB', size, (50,60,70)).save(source)
    assert s.square_cover(str(source), str(tmp_path / 'cache')) != str(target)


def test_center_crop_and_edge_mean(tmp_path):
    source = tmp_path / 'source.png'
    image = Image.new('RGB', (110,100), (0,0,0))
    image.paste((255,0,0), (5,0,105,100))
    image.save(source)
    with Image.open(s.square_cover(str(source), str(tmp_path / 'cache'))) as squared:
        assert squared.getextrema() == ((255,255),(0,0),(0,0))
    image = Image.new('RGB',(20,40),(10,20,30))
    image.paste((250,0,0),(1,1,19,39)); image.save(source)
    with Image.open(s.square_cover(str(source), str(tmp_path / 'cache'))) as squared:
        assert squared.getpixel((0,0)) == (10,20,30)
        assert squared.getpixel((11,1)) == (250,0,0)


def test_resolver_squares_external_and_embedded(tmp_path, monkeypatch):
    source = tmp_path / 'source.png'
    Image.new('RGB',(80,30)).save(source)
    cache = str(tmp_path / 'cache')
    external = s.resolve_track_artwork({'cover_rel':'cover'}, {'cover':str(source)}, str(tmp_path), cache)
    monkeypatch.setattr(s, 'extract_embedded_artwork', lambda *_: str(source))
    embedded = s.resolve_track_artwork({'cache_rel':'audio'}, {'audio':str(source)}, str(tmp_path), cache)
    assert external == embedded
    assert Image.open(external).size == (80,80)


def test_refresh_replaces_existing_art_and_preserves_protected_files(tmp_path):
    import argparse
    import json
    import struct
    from test_artwork_backfill import _init_ipod_with_tracks, _mtrack
    mount = tmp_path / 'video'
    _init_ipod_with_tracks(mount, [('Song', 1, 'song.m4a', 17)])
    cache = tmp_path / 'cache'; cache.mkdir()
    source = cache / 'folder.png'
    Image.new('RGB',(80,72),(100,20,30)).save(source)
    manifest = tmp_path / 'manifest.json'
    manifest.write_text(json.dumps({'schema_version':2, 'tracks':[
        _mtrack('Song',1,rel='song.m4a',cover_rel='folder.png')]}))
    args = argparse.Namespace(mount=str(mount),device='video',manifest=str(manifest),
        cache_dir=str(cache),backup_dir=str(tmp_path/'backups'),dry_run=False,
        artwork=True,artwork_only=True,likes_inbox='')
    s.sync_ipod(args)
    protected = {p.relative_to(mount):p.read_bytes() for p in mount.rglob('*') if p.is_file()
                 and 'Artwork' not in p.parts and p.name != 'iTunesDB'}
    path = mount / 'iPod_Control/iTunes/iTunesDB'; before = path.read_bytes()
    old_pixels = {p.name:p.read_bytes() for p in (mount/'iPod_Control/Artwork').glob('*.ithmb')}
    Image.new('RGB',(80,72),(10,200,30)).save(source)
    args.refresh_artwork = True
    args.dry_run = True
    assert s.sync_ipod(args) == 1
    assert path.read_bytes() == before
    args.dry_run = False
    s.sync_ipod(args)
    assert s.artwork_field_diff(before,path.read_bytes())['other_changed_bytes'] == 0
    for dbid,pos in s.artwork_records(before).items():
        assert path.read_bytes()[pos+352:pos+356] == before[pos+352:pos+356]
    for rel,data in protected.items():
        assert (mount/rel).read_bytes() == data
    art = (mount/'iPod_Control/Artwork/ArtworkDB').read_bytes()
    for pos in s.artwork_entries(art).values():
        size = struct.unpack_from('<I',art,pos+8)[0]
        chunk = art[pos:pos+size]
        off = 0
        while (off := chunk.find(b'mhni',off)) >= 0:
            vp,hp,h,w = struct.unpack_from('<hhhh',chunk,off+28)
            assert vp == hp == 0 and h == w
            off += 4
    assert any(p.read_bytes() != old_pixels.get(p.name) for p in (mount/'iPod_Control/Artwork').glob('*.ithmb'))
    after = path.read_bytes()
    with pytest.raises(SystemExit, match='Unresolved artwork'):
        source.unlink()
        s.sync_ipod(args)
    assert path.read_bytes() == after


def test_exif_orientation_is_applied_before_crop(tmp_path):
    source = tmp_path / 'oriented.png'
    image = Image.new('RGB',(4,2),(0,0,0))
    image.putpixel((0,0),(255,0,0))
    exif = image.getexif(); exif[274] = 6
    image.save(source, exif=exif)
    with Image.open(s.square_cover(str(source),str(tmp_path/'cache'))) as squared:
        assert squared.size == (4,4)
        assert squared.getpixel((2,0)) == (255,0,0)
        assert squared.getexif().get(274) is None


def test_refresh_requires_artwork_only():
    import argparse
    with pytest.raises(SystemExit, match='requires --artwork-only'):
        s.sync_ipod(argparse.Namespace(refresh_artwork=True, artwork_only=False))
