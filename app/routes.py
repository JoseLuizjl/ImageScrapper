from __future__ import annotations

import csv
import io
import mimetypes
import time
import zipfile
from collections import Counter
from threading import Lock, Thread
from typing import Any
from urllib.parse import urlparse
from uuid import uuid4

import requests
from flask import Blueprint, flash, jsonify, redirect, render_template, request, send_file, session, url_for

from .scraper import ScrapeOptions, download_images_from_url


main = Blueprint("main", __name__)

FORMAT_OPTIONS = [
    ("jpg", "JPG"),
    ("png", "PNG"),
    ("webp", "WEBP"),
    ("gif", "GIF"),
    ("svg", "SVG"),
    ("avif", "AVIF"),
]
DEFAULT_FILTERS = {
    "urlLink": "",
    "maxImages": "ALL",
    "minWidth": 0,
    "minHeight": 0,
    "formats": [value for value, _ in FORMAT_OPTIONS],
    "sameDomain": False,
    "includeBackgrounds": True,
    "scrollRounds": "ALL",
    "appendResults": False,
}
REQUEST_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0 Safari/537.36"
    ),
    "Accept": "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8",
}
_IMAGE_CACHE: dict[str, list[dict[str, Any]]] = {}
_CACHE_LOCK = Lock()
_SCRAPE_JOBS: dict[str, dict[str, Any]] = {}
_JOB_LOCK = Lock()


@main.route("/", methods=["GET", "POST"])
def index():
    if request.method == "POST":
        filters = _filters_from_form()
        session["last_filters"] = filters

        if not filters["urlLink"]:
            flash("Paste a valid URL before starting a scrape.", "error")
            return redirect(url_for("main.index"))

        options = ScrapeOptions(
            max_images=filters["maxImages"],
            min_width=filters["minWidth"],
            min_height=filters["minHeight"],
            formats=tuple(filters["formats"]),
            same_domain=filters["sameDomain"],
            include_backgrounds=filters["includeBackgrounds"],
            scroll_rounds=filters["scrollRounds"],
        )

        try:
            new_images = download_images_from_url(filters["urlLink"], options)
        except RuntimeError as exc:
            flash(str(exc), "error")
            return redirect(url_for("main.index"))

        if filters["appendResults"]:
            images = _merge_images(_get_cached_images(), new_images)
        else:
            images = _merge_images([], new_images)

        _set_cached_images(images)
        flash(f"Found {len(new_images)} image candidates. Showing {len(images)} unique results.", "success")
        return redirect(url_for("main.index"))

    images = _get_cached_images()
    filters = session.get("last_filters", DEFAULT_FILTERS.copy())
    return render_template(
        "index.html",
        images=images,
        filters=filters,
        formats=FORMAT_OPTIONS,
        stats=_build_stats(images),
        active_job_id=session.get("active_job_id"),
    )


@main.route("/scrape", methods=["POST"])
def start_scrape():
    filters = _filters_from_form()
    session["last_filters"] = filters

    if not filters["urlLink"]:
        return jsonify({"ok": False, "error": "Paste a valid URL before starting a scrape."}), 400

    cache_key = _cache_key()
    base_images = _get_cached_images() if filters["appendResults"] else []
    if not filters["appendResults"]:
        _set_cached_images([])

    job_id = uuid4().hex
    job = {
        "id": job_id,
        "status": "running",
        "error": "",
        "message": "Starting browser...",
        "images": list(base_images),
        "started_at": time.time(),
        "finished_at": None,
    }

    with _JOB_LOCK:
        _SCRAPE_JOBS[job_id] = job

    worker = Thread(
        target=_run_scrape_job,
        args=(job_id, cache_key, filters, base_images),
        daemon=True,
    )
    worker.start()

    session["active_job_id"] = job_id
    return jsonify({"ok": True, "job_id": job_id, "images": job["images"], "stats": _build_stats(job["images"])})


@main.route("/scrape/status/<job_id>", methods=["GET"])
def scrape_status(job_id: str):
    with _JOB_LOCK:
        job = _SCRAPE_JOBS.get(job_id)
        if not job:
            return jsonify({"ok": False, "error": "Scrape job not found."}), 404

        images = list(job["images"])
        payload = {
            "ok": True,
            "job_id": job_id,
            "status": job["status"],
            "error": job["error"],
            "message": job["message"],
            "images": images,
            "stats": _build_stats(images),
        }

    return jsonify(payload)


@main.route("/download", methods=["GET"])
def download_images():
    images = _get_cached_images()

    if not images:
        flash("There are no images to download yet.", "error")
        return redirect(url_for("main.index"))

    return _zip_images_response(images, "scraped_images.zip", json_errors=False)


@main.route("/export.json", methods=["GET"])
def export_json():
    images = _get_cached_images()
    if not images:
        flash("There are no images to export yet.", "error")
        return redirect(url_for("main.index"))

    return jsonify({"images": images, "stats": _build_stats(images)})


@main.route("/export.csv", methods=["GET"])
def export_csv():
    images = _get_cached_images()
    if not images:
        flash("There are no images to export yet.", "error")
        return redirect(url_for("main.index"))

    output = io.StringIO()
    writer = csv.DictWriter(
        output,
        fieldnames=["url", "host", "format", "width", "height", "kind", "alt", "source"],
        extrasaction="ignore",
    )
    writer.writeheader()
    writer.writerows(images)

    csv_buffer = io.BytesIO(output.getvalue().encode("utf-8-sig"))
    return send_file(
        csv_buffer,
        mimetype="text/csv",
        as_attachment=True,
        download_name="scraped_images.csv",
    )


@main.route("/download-selected", methods=["POST"])
def download_selected_images():
    requested_urls = request.get_json(silent=True, cache=False) or {}
    selected_urls = set(requested_urls.get("urls") or [])
    if not selected_urls:
        return jsonify({"ok": False, "error": "Select at least one image first."}), 400

    images = [image for image in _get_cached_images() if image.get("url") in selected_urls]
    if not images:
        return jsonify({"ok": False, "error": "Selected images are no longer available."}), 400

    return _zip_images_response(images, "selected_images.zip", json_errors=True)


def _zip_images_response(images: list[dict[str, Any]], download_name: str, json_errors: bool):
    zip_buffer = io.BytesIO()
    saved_count = 0

    with requests.Session() as client:
        with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED) as zip_file:
            for idx, image in enumerate(images, start=1):
                try:
                    response = client.get(image["url"], headers=REQUEST_HEADERS, timeout=15)
                    response.raise_for_status()
                except requests.RequestException:
                    continue

                content_type = response.headers.get("Content-Type", "").split(";", 1)[0].lower()
                if not _looks_like_image(content_type, image):
                    continue

                extension = _download_extension(image, content_type)
                zip_file.writestr(f"image_{idx:03d}.{extension}", response.content)
                saved_count += 1

    if saved_count == 0:
        message = "The scraper found image URLs, but none could be downloaded by the server."
        if json_errors:
            return jsonify({"ok": False, "error": message}), 400

        flash(message, "error")
        return redirect(url_for("main.index"))

    zip_buffer.seek(0)
    return send_file(
        zip_buffer,
        mimetype="application/zip",
        as_attachment=True,
        download_name=download_name,
    )


@main.route("/clear", methods=["POST"])
def clear_images():
    _set_cached_images([])
    session.pop("images", None)
    session.pop("active_job_id", None)
    flash("Results cleared.", "success")
    return redirect(url_for("main.index"))


def _run_scrape_job(
    job_id: str,
    cache_key: str,
    filters: dict[str, Any],
    base_images: list[dict[str, Any]],
) -> None:
    options = ScrapeOptions(
        max_images=filters["maxImages"],
        min_width=filters["minWidth"],
        min_height=filters["minHeight"],
        formats=tuple(filters["formats"]),
        same_domain=filters["sameDomain"],
        include_backgrounds=filters["includeBackgrounds"],
        scroll_rounds=filters["scrollRounds"],
    )

    def on_image(image: dict[str, Any]) -> None:
        with _JOB_LOCK:
            job = _SCRAPE_JOBS.get(job_id)
            if not job:
                return

            job["images"] = _merge_images(job["images"], [image])
            job["message"] = f"Found {len(job['images'])} image candidates..."
            live_images = list(job["images"])

        _set_cached_images_for_key(cache_key, live_images)

    try:
        scraped_images = download_images_from_url(filters["urlLink"], options, on_image=on_image)
        final_images = _merge_images(base_images, scraped_images)
        _set_cached_images_for_key(cache_key, final_images)

        with _JOB_LOCK:
            job = _SCRAPE_JOBS.get(job_id)
            if job:
                job["status"] = "done"
                job["message"] = f"Finished with {len(final_images)} unique results."
                job["images"] = final_images
                job["finished_at"] = time.time()
    except RuntimeError as exc:
        with _JOB_LOCK:
            job = _SCRAPE_JOBS.get(job_id)
            if job:
                job["status"] = "error"
                job["error"] = str(exc)
                job["message"] = str(exc)
                job["finished_at"] = time.time()


def _filters_from_form() -> dict[str, Any]:
    selected_formats = [
        item for item in request.form.getlist("formats") if item in {value for value, _ in FORMAT_OPTIONS}
    ]

    return {
        "urlLink": request.form.get("urlLink", "").strip(),
        "maxImages": _image_limit_from_form(request.form.get("maxImages")),
        "minWidth": _clamped_int(request.form.get("minWidth"), 0, 0, 8000),
        "minHeight": _clamped_int(request.form.get("minHeight"), 0, 0, 8000),
        "formats": selected_formats,
        "sameDomain": request.form.get("sameDomain") == "on",
        "includeBackgrounds": request.form.get("includeBackgrounds") == "on",
        "scrollRounds": _scroll_rounds_from_form(request.form.get("scrollRounds")),
        "appendResults": request.form.get("appendResults") == "on",
    }


def _clamped_int(value: str | None, default: int, minimum: int, maximum: int) -> int:
    try:
        parsed = int(value or default)
    except (TypeError, ValueError):
        parsed = default
    return max(min(parsed, maximum), minimum)


def _image_limit_from_form(value: str | None) -> int | None:
    cleaned = (value or "").strip()
    if not cleaned or cleaned.casefold() == "all":
        return None

    try:
        parsed = int(cleaned)
    except (TypeError, ValueError):
        return None

    return max(parsed, 1)


def _scroll_rounds_from_form(value: str | None) -> int | None:
    cleaned = (value or "").strip()
    if not cleaned or cleaned.casefold() == "all":
        return None

    try:
        parsed = int(cleaned)
    except (TypeError, ValueError):
        return None

    return max(min(parsed, 200), 1)


def _cache_key() -> str:
    if "image_cache_key" not in session:
        session["image_cache_key"] = uuid4().hex
    return session["image_cache_key"]


def _get_cached_images() -> list[dict[str, Any]]:
    cache_key = _cache_key()
    with _CACHE_LOCK:
        if cache_key not in _IMAGE_CACHE and session.get("images"):
            _IMAGE_CACHE[cache_key] = [_normalize_image(item) for item in session.get("images", [])]
            session.pop("images", None)
        return list(_IMAGE_CACHE.setdefault(cache_key, []))


def _set_cached_images(images: list[dict[str, Any]]) -> None:
    _set_cached_images_for_key(_cache_key(), images)


def _set_cached_images_for_key(cache_key: str, images: list[dict[str, Any]]) -> None:
    with _CACHE_LOCK:
        _IMAGE_CACHE[cache_key] = list(images)


def _normalize_image(item: Any) -> dict[str, Any]:
    if isinstance(item, dict):
        url = item.get("url", "")
        return {
            "url": url,
            "host": item.get("host") or urlparse(url).netloc,
            "format": item.get("format") or "UNKNOWN",
            "width": int(item.get("width") or 0),
            "height": int(item.get("height") or 0),
            "kind": item.get("kind") or "image",
            "alt": item.get("alt") or "",
            "source": item.get("source") or "",
        }

    url = str(item)
    return {
        "url": url,
        "host": urlparse(url).netloc,
        "format": "UNKNOWN",
        "width": 0,
        "height": 0,
        "kind": "image",
        "alt": "",
        "source": "",
    }


def _merge_images(current_images: list[dict[str, Any]], new_images: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    for image in [*current_images, *new_images]:
        normalized = _normalize_image(image)
        if normalized["url"]:
            merged[normalized["url"]] = normalized
    return list(merged.values())


def _build_stats(images: list[dict[str, Any]]) -> dict[str, Any]:
    formats = Counter(image.get("format", "UNKNOWN") for image in images)
    hosts = Counter(image.get("host", "") for image in images if image.get("host"))
    large_images = sum(
        1 for image in images if int(image.get("width") or 0) >= 1200 or int(image.get("height") or 0) >= 900
    )

    return {
        "total": len(images),
        "hosts": len(hosts),
        "formats": len(formats),
        "large": large_images,
        "top_hosts": hosts.most_common(4),
    }


def _looks_like_image(content_type: str, image: dict[str, Any]) -> bool:
    if content_type.startswith("image/"):
        return True
    return image.get("format", "").lower() == "svg" and content_type in {"text/xml", "application/xml"}


def _download_extension(image: dict[str, Any], content_type: str) -> str:
    from_metadata = image.get("format", "").lower()
    if from_metadata and from_metadata != "unknown":
        return "jpg" if from_metadata == "jpeg" else from_metadata

    guessed = mimetypes.guess_extension(content_type or "")
    if not guessed:
        return "jpg"

    return guessed.lstrip(".").replace("jpeg", "jpg")
