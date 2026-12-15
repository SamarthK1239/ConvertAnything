"""Exercise the actual local web/worker workflow with a synthetic image."""

import io
import sys

from PIL import Image
from playwright.sync_api import expect, sync_playwright


def main() -> None:
    url = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
    image = io.BytesIO()
    Image.new("RGB", (40, 30), "green").save(image, "JPEG")
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(url)
        expect(page.get_by_role("heading", name="ConvertAnything")).to_be_visible()
        page.select_option("#converter", "jpeg-png")
        page.set_input_files(
            "#files",
            {
                "name": "browser-fixture.jpg",
                "mimeType": "image/jpeg",
                "buffer": image.getvalue(),
            },
        )
        page.get_by_role("button", name="Convert", exact=True).click()
        card = page.locator("article").filter(has_text="browser-fixture.jpg").first
        expect(card.get_by_role("link", name="Download PNG")).to_be_visible(timeout=60000)
        with page.expect_download() as downloaded:
            card.get_by_role("link", name="Download PNG").click()
        assert downloaded.value.failure() is None
        card.get_by_role("button", name="Preview").click()
        expect(page.locator("dialog")).to_be_visible()
        expect(page.frame_locator("iframe").get_by_role("heading", name="Before")).to_be_visible()
        page.get_by_role("button", name="Close preview").click()
        page.reload()
        expect(
            page.locator("article")
            .filter(has_text="browser-fixture.jpg")
            .first.get_by_role("link", name="Download PNG")
        ).to_be_visible()
        page.select_option("#converter", "html-epub")
        page.set_input_files(
            "#files",
            {
                "name": "browser.html",
                "mimeType": "text/html",
                "buffer": b"<h1>Browser chapter</h1><p>Browser EPUB sentinel.</p>",
            },
        )
        page.get_by_role("button", name="Convert", exact=True).click()
        ebook = page.locator("article").filter(has_text="browser.html").first
        expect(ebook.get_by_role("link", name="Download EPUB")).to_be_visible(timeout=60000)
        ebook.get_by_role("button", name="Preview").click()
        expect(
            page.frame_locator("iframe").get_by_text("Browser EPUB sentinel.", exact=False)
        ).to_be_visible()
        assert not errors, errors
        browser.close()
        print("Browser image/EPUB conversion, previews, download and refresh passed.")


if __name__ == "__main__":
    main()
