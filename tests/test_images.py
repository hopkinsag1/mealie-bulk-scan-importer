import pytest
from PIL import Image

from mealie_bulk_scan_importer.images import ImageError, make_page_copy, rotate_page_copy


def open_copy(path):
    with Image.open(path) as picture:
        picture.load()
        return picture.copy()


def test_exif_orientation_is_applied(tmp_path):
    picture = Image.new("RGB", (60, 30), "white")
    exif = Image.Exif()
    exif[0x0112] = 6  # stored sideways: must be turned clockwise to be upright
    scan = tmp_path / "card.jpg"
    picture.save(scan, exif=exif)
    copy = open_copy(make_page_copy(scan, tmp_path / "out" / "card.jpg.jpg"))
    assert copy.size == (30, 60)


def test_no_exif_is_carried_over(tmp_path):
    exif = Image.Exif()
    exif[0x0112] = 1
    exif[0x010F] = "Some Camera"
    scan = tmp_path / "card.jpg"
    Image.new("RGB", (20, 20), "white").save(scan, exif=exif)
    copy = open_copy(make_page_copy(scan, tmp_path / "card.jpg.jpg"))
    assert len(copy.getexif()) == 0


def test_big_scan_is_shrunk_to_the_limit(tmp_path):
    scan = tmp_path / "big.png"
    Image.new("RGB", (4800, 1200), "white").save(scan)
    copy = open_copy(make_page_copy(scan, tmp_path / "big.jpg"))
    assert copy.size == (2400, 600)


def test_small_scan_is_never_enlarged(tmp_path):
    scan = tmp_path / "small.png"
    Image.new("RGB", (300, 200), "white").save(scan)
    assert open_copy(make_page_copy(scan, tmp_path / "small.jpg")).size == (300, 200)


def test_transparency_turns_white(tmp_path):
    scan = tmp_path / "clear.png"
    Image.new("RGBA", (10, 10), (255, 0, 0, 0)).save(scan)
    copy = open_copy(make_page_copy(scan, tmp_path / "clear.jpg"))
    assert copy.mode == "RGB"
    assert min(copy.getpixel((5, 5))) >= 250


def test_palette_with_transparency_turns_white(tmp_path):
    picture = Image.new("P", (10, 10), 0)
    picture.putpalette([255, 0, 0] * 256)
    scan = tmp_path / "palette.png"
    picture.save(scan, transparency=0)
    copy = open_copy(make_page_copy(scan, tmp_path / "palette.jpg"))
    assert min(copy.getpixel((5, 5))) >= 250


@pytest.mark.parametrize("mode", ["CMYK", "L", "1", "LA"])
def test_other_modes_become_rgb(tmp_path, mode):
    scan = tmp_path / "other.tif"
    Image.new(mode, (20, 20)).save(scan)
    assert open_copy(make_page_copy(scan, tmp_path / "other.jpg")).mode == "RGB"


def test_sixteen_bit_grey_keeps_its_brightness(tmp_path):
    scan = tmp_path / "deep.tif"
    Image.new("I;16", (20, 20), 32768).save(scan)
    value = open_copy(make_page_copy(scan, tmp_path / "deep.jpg")).getpixel((5, 5))
    assert 120 <= value[0] <= 136  # about half grey, not clipped to white


def test_pdf_first_page_is_drawn(tmp_path):
    scan = tmp_path / "doc.pdf"
    first = Image.new("RGB", (200, 100), "white")
    second = Image.new("RGB", (50, 50), "black")
    first.save(scan, save_all=True, append_images=[second])
    copy = open_copy(make_page_copy(scan, tmp_path / "doc.pdf.jpg"))
    assert max(copy.size) in range(2390, 2410)
    assert copy.size[0] > copy.size[1]  # page 1 is the wide one
    assert min(copy.getpixel((10, 10))) > 200  # white page, not the black second page


def test_heic_if_it_can_be_made(tmp_path):
    pillow_heif = pytest.importorskip("pillow_heif")
    scan = tmp_path / "phone.heic"
    try:
        pillow_heif.from_pillow(Image.new("RGB", (64, 48), "white")).save(scan)
    except Exception as exc:  # no encoder in this build of pillow-heif
        pytest.skip(f"cannot write HEIC here: {exc}")
    assert open_copy(make_page_copy(scan, tmp_path / "phone.jpg")).size == (64, 48)


def test_corrupt_file_gives_image_error(tmp_path):
    scan = tmp_path / "broken.jpg"
    scan.write_bytes(b"this is not a picture")
    dest = tmp_path / "pages" / "broken.jpg"
    with pytest.raises(ImageError, match="broken.jpg"):
        make_page_copy(scan, dest)
    assert not dest.exists()


def test_corrupt_pdf_gives_image_error(tmp_path):
    scan = tmp_path / "broken.pdf"
    scan.write_bytes(b"%PDF-1.4 not really")
    with pytest.raises(ImageError):
        make_page_copy(scan, tmp_path / "broken.jpg")


def test_failed_write_leaves_no_partial_file(tmp_path, monkeypatch):
    scan = tmp_path / "card.png"
    Image.new("RGB", (20, 20), "white").save(scan)
    dest = tmp_path / "pages" / "card.jpg"

    def boom(self, fp, *args, **kwargs):
        fp.write_bytes(b"half")
        raise OSError("disk full")

    monkeypatch.setattr(Image.Image, "save", boom)
    with pytest.raises(ImageError):
        make_page_copy(scan, dest)
    assert not dest.exists()
    assert list(dest.parent.iterdir()) == []


def test_rotation_is_clockwise(tmp_path):
    dest = tmp_path / "page.jpg"
    picture = Image.new("RGB", (40, 20), "white")
    picture.paste((0, 0, 0), (0, 0, 10, 10))  # black square at the top left
    picture.save(dest, quality=100)
    rotate_page_copy(dest, 90)
    turned = open_copy(dest)
    assert turned.size == (20, 40)
    assert turned.getpixel((15, 5))[0] < 60  # top left went to the top right
    assert turned.getpixel((5, 5))[0] > 200


def test_rotation_180_and_270_and_zero(tmp_path):
    dest = tmp_path / "page.jpg"
    picture = Image.new("RGB", (40, 20), "white")
    picture.paste((0, 0, 0), (0, 0, 10, 10))
    picture.save(dest, quality=100)
    rotate_page_copy(dest, 0)
    assert open_copy(dest).getpixel((5, 5))[0] < 60
    rotate_page_copy(dest, 180)
    assert open_copy(dest).getpixel((35, 15))[0] < 60  # bottom right
    rotate_page_copy(dest, 180)
    rotate_page_copy(dest, 270)
    turned = open_copy(dest)
    assert turned.size == (20, 40)
    assert turned.getpixel((5, 35))[0] < 60  # three quarter turns: bottom left


def test_rotation_rejects_odd_angles(tmp_path):
    dest = tmp_path / "page.jpg"
    Image.new("RGB", (10, 10)).save(dest)
    with pytest.raises(ImageError):
        rotate_page_copy(dest, 45)

