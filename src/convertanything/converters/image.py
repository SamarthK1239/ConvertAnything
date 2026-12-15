import io
import warnings
from pathlib import Path

from PIL import Image, ImageCms, ImageOps, UnidentifiedImageError

from convertanything.config import ConversionError
from convertanything.converters.base import Options
from convertanything.processes import Context


def load_image(source: Path, max_pixels: int, jpeg_only: bool = False) -> Image.Image:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(source) as image:
                if jpeg_only and image.format != "JPEG":
                    raise ConversionError("The uploaded file is not a JPEG image.")
                if image.width * image.height > max_pixels:
                    raise ConversionError("Image exceeds the configured pixel limit.")
                image.load()
                result = ImageOps.exif_transpose(image)
                profile = image.info.get("icc_profile")
                if image.mode == "CMYK":
                    if profile:
                        converted = ImageCms.profileToProfile(
                            result,
                            ImageCms.ImageCmsProfile(io.BytesIO(profile)),
                            ImageCms.createProfile("sRGB"),
                            outputMode="RGB",
                        )
                        if converted is None:
                            raise ConversionError("Color conversion did not produce an image.")
                        result = converted
                    else:
                        result = result.convert("RGB")
                elif result.mode not in ("RGB", "RGBA", "L", "LA"):
                    result = result.convert("RGBA" if "transparency" in image.info else "RGB")
                result.info.pop("exif", None)
                return result.copy()
    except (
        UnidentifiedImageError,
        OSError,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
        ImageCms.PyCMSError,
    ) as exc:
        raise ConversionError("Image is corrupt, unsafe, or has an invalid color profile.") from exc


def convert(source: Path, output: Path, options: Options, ctx: Context) -> None:
    ctx.stage("Converting image")
    image = load_image(source, ctx.settings.max_pixels, jpeg_only=True)
    image.save(output, format="PNG")
    with Image.open(output) as check:
        check.verify()
    image.thumbnail((1000, 1000))
    image.save(ctx.root / "preview.png", format="PNG")
    # PNG is lossless relative to the decoded JPEG, so both previews share the same pixels.
    ctx.check()
