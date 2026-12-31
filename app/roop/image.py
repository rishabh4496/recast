"""Safe Pillow entry points for Recast's supported image formats."""

SUPPORTED_IMAGE_FORMATS = ("PNG", "JPEG", "WEBP")
MAX_IMAGE_PIXELS = 80_000_000
MAX_ANIMATED_IMAGE_PIXELS = 100_000_000


class ImageTooLargeError(ValueError):
    """An image or animation would exceed Recast's decoded-pixel budget."""


def open_image(source, formats=SUPPORTED_IMAGE_FORMATS):
    """Open an allowed image only when its decoded frames fit Recast's memory budget."""
    from PIL import Image

    picture = Image.open(source, formats=formats)
    pixels = picture.width * picture.height
    frame_count = max(1, getattr(picture, "n_frames", 1))
    if pixels > MAX_IMAGE_PIXELS or pixels * frame_count > MAX_ANIMATED_IMAGE_PIXELS:
        picture.close()
        raise ImageTooLargeError("This picture is too large")
    return picture
