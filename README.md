# Image Scraper

Image Scraper is a Flask web application for collecting image URLs from a target web page, reviewing the results in a modern gallery, and exporting or downloading the images.

## What It Does

- Opens a target URL with Selenium and Microsoft Edge.
- Scrolls through the page to discover lazy-loaded images.
- Finds images from standard tags, responsive sources, CSS backgrounds, metadata, JSON-LD structured data, video posters, linked image files, and browser network resource entries.
- Filters results by image format, minimum width, minimum height, same-domain mode, and CSS background inclusion.
- Lets the user choose a fixed collection limit or `ALL`.
- Lets the user choose a fixed scroll count or `ALL`.
- Shows results live while scraping.
- Displays image metadata such as host, format, dimensions, kind, alt text, and source URL.
- Supports gallery search, sorting, host filtering, format filtering, density modes, pagination, and image preview.
- Lets users select images, copy URLs, download selected images, download all images, or export metadata as JSON or CSV.

## Main Features

- Unlimited collection mode with `ALL`
- Live scraping progress
- Paginated gallery with `10`, `50`, `100`, or `All` display options
- Search by host, format, size, URL, kind, or alt text
- Sort by newest, largest, smallest, format, or host
- Filter by host and format
- Compact, comfortable, and large gallery density modes
- Image preview modal
- Select page, clear selection, copy URLs, and download selected images
- Download all images as a ZIP file
- Export results as JSON or CSV

## Requirements

- Python 3.11 or newer
- Microsoft Edge
- Edge WebDriver support available to Selenium
- Python dependencies from `requirements.txt`

## Setup

```powershell
python -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt
```

## Run

```powershell
python run.py
```

Then open:

```text
http://127.0.0.1:5000/
```

## Usage

1. Paste a target page URL.
2. Choose collection settings such as `Collect`, minimum dimensions, formats, same-domain mode, CSS backgrounds, and scroll count.
3. Click `Search images`.
4. Review images in the gallery.
5. Use search, filters, sorting, density, preview, pagination, and selection tools.
6. Download all images, download selected images, or export metadata as JSON or CSV.

## Notes

- `ALL` removes the fixed image-count limit, but scraping still depends on what the target page exposes in the browser.
- Some websites block automated browsers or protect image URLs.
- Downloading can fail for images that require authentication, cookies, hotlink permissions, or special request headers.
