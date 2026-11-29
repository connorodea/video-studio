import hashlib
import io

import pytest
from PIL import Image, PngImagePlugin

from video_studio.ingest import UploadRejected, finalize
from video_studio.raster_asset import canonical_png, decode_image


def _png(image, **kwargs):
    out = io.BytesIO()
    image.save(out, format="PNG", **kwargs)
    return out.getvalue()


@pytest.mark.parametrize("key", ["xmp", "transparency"])
@pytest.mark.parametrize("decode", [decode_image, canonical_png])
def test_malformed_reserved_metadata_is_rejected(key, decode):
    metadata = PngImagePlugin.PngInfo()
    metadata.add_text(key, "not structured metadata")
    source = _png(Image.new("RGB", (32, 24), "red"), pnginfo=metadata)
    with pytest.raises(ValueError, match="invalid raster image"):
        decode(source)


@pytest.mark.parametrize("mode", ["RGB", "RGBA", "P"])
def test_valid_text_metadata_is_stripped(mode):
    metadata = PngImagePlugin.PngInfo()
    metadata.add_text("Comment", "ordinary text")
    source = _png(Image.new(mode, (32, 24)), pnginfo=metadata)
    with Image.open(io.BytesIO(canonical_png(source))) as result:
        assert result.mode == "RGBA"
        assert result.size == (32, 24)
        assert "Comment" not in result.info


def test_valid_rgb_transparency_is_preserved():
    image = Image.new("RGB", (32, 24), "red")
    image.putpixel((1, 1), (0, 0, 255))
    source = _png(image, transparency=(255, 0, 0))
    with decode_image(source) as decoded:
        assert decoded.getpixel((0, 0)) == (255, 0, 0, 0)
        assert decoded.getpixel((1, 1)) == (0, 0, 255, 255)


def test_valid_jpeg_orientation_is_preserved():
    image = Image.new("RGB", (32, 24), "red")
    exif = Image.Exif()
    exif[274] = 6
    out = io.BytesIO()
    image.save(out, format="JPEG", exif=exif)
    with decode_image(out.getvalue()) as decoded:
        assert decoded.size == (24, 32)
        assert not decoded.getexif()


@pytest.mark.parametrize("key", ["xmp", "transparency"])
def test_invalid_metadata_rejects_and_removes_partial_upload(key, tmp_path):
    metadata = PngImagePlugin.PngInfo()
    metadata.add_text(key, "not structured metadata")
    buffer = io.BytesIO()
    Image.new("RGB", (32, 32), "red").save(buffer, format="PNG", pnginfo=metadata)
    part, dest = tmp_path / "source.part", tmp_path / "source"
    part.write_bytes(buffer.getvalue())
    with pytest.raises(UploadRejected, match="bounded single-frame"):
        finalize(part, dest, 60, image_filename="still.png")
    assert not part.exists()
    assert not dest.exists()


def test_valid_text_metadata_finalizes_without_rewriting_upload(tmp_path):
    metadata = PngImagePlugin.PngInfo()
    metadata.add_text("Comment", "ordinary text")
    buffer = io.BytesIO()
    Image.new("RGB", (32, 32), "red").save(buffer, format="PNG", pnginfo=metadata)
    data = buffer.getvalue()
    part, dest = tmp_path / "source.part", tmp_path / "source"
    part.write_bytes(data)
    info, digest = finalize(part, dest, 60, image_filename="still.png")
    assert (info.container, info.width, info.height) == ("png", 32, 32)
    assert digest == hashlib.sha256(data).hexdigest()
    assert dest.read_bytes() == data
    assert not part.exists()
