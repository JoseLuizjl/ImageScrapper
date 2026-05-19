from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import unquote, urljoin, urlparse

from selenium import webdriver
from selenium.common.exceptions import TimeoutException, WebDriverException
from selenium.webdriver.common.by import By
from selenium.webdriver.edge.service import Service
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait


IMAGE_EXTENSIONS = {"jpg", "jpeg", "png", "gif", "webp", "avif", "bmp", "svg"}


@dataclass(frozen=True)
class ScrapeOptions:
    max_images: int | None = None
    min_width: int = 0
    min_height: int = 0
    formats: tuple[str, ...] = ()
    same_domain: bool = False
    include_backgrounds: bool = True
    scroll_rounds: int | None = None
    wait_seconds: int = 12


ImageCallback = Callable[[dict[str, Any]], None]


def download_images_from_url(
    url: str,
    options: ScrapeOptions | None = None,
    on_image: ImageCallback | None = None,
) -> list[dict[str, Any]]:
    options = options or ScrapeOptions()
    driver = _build_driver(options)

    try:
        driver.set_page_load_timeout(max(options.wait_seconds + 8, 12))
        driver.get(url)
        WebDriverWait(driver, options.wait_seconds).until(
            EC.presence_of_element_located((By.TAG_NAME, "body"))
        )

        discovered: dict[str, dict[str, Any]] = {}
        last_height = 0
        stable_rounds = 0

        _prepare_page_for_discovery(driver)
        max_rounds = max(options.scroll_rounds, 1) if options.scroll_rounds is not None else 200

        for _ in range(max_rounds + 1):
            _collect_images(driver, url, options, discovered, on_image)

            if _reached_image_limit(discovered, options):
                break

            current_height = _page_height(driver)
            driver.execute_script(
                """
                const step = Math.max(window.innerHeight * 0.85, 720);
                window.scrollTo(0, window.scrollY + step);
                window.dispatchEvent(new Event("scroll"));
                window.dispatchEvent(new Event("resize"));
                """
            )
            time.sleep(0.75)

            new_height = _page_height(driver)
            if new_height == last_height or new_height == current_height:
                stable_rounds += 1
            else:
                stable_rounds = 0
            last_height = new_height

            if stable_rounds >= 3:
                driver.execute_script("window.scrollTo(0, document.body.scrollHeight);")
                time.sleep(0.5)
                _collect_images(driver, url, options, discovered, on_image)
                break

        images = list(discovered.values())
        return images[: options.max_images] if options.max_images is not None else images
    except TimeoutException as exc:
        raise RuntimeError("The page took too long to load. Try a lower image limit or a simpler URL.") from exc
    except WebDriverException as exc:
        raise RuntimeError(f"Selenium could not open this page: {exc.msg}") from exc
    finally:
        driver.quit()


def _build_driver(options: ScrapeOptions) -> webdriver.Edge:
    edge_options = webdriver.EdgeOptions()
    edge_options.add_argument("--headless=new")
    edge_options.add_argument("--disable-gpu")
    edge_options.add_argument("--disable-dev-shm-usage")
    edge_options.add_argument("--no-sandbox")
    edge_options.add_argument("--window-size=1440,1200")
    edge_options.add_argument("--log-level=3")
    edge_options.page_load_strategy = "eager"

    service = Service()
    driver = webdriver.Edge(service=service, options=edge_options)
    driver.implicitly_wait(1)
    return driver


def _collect_images(
    driver: webdriver.Edge,
    requested_url: str,
    options: ScrapeOptions,
    discovered: dict[str, dict[str, Any]],
    on_image: ImageCallback | None = None,
) -> None:
    base_url = driver.current_url or requested_url
    candidates = driver.execute_script(_DISCOVERY_SCRIPT, options.include_backgrounds)

    for candidate in candidates:
        image_url = _absolute_url(candidate.get("url"), base_url)
        if not image_url or image_url in discovered:
            continue

        extension = _extension_from_url(image_url)
        width = _as_int(candidate.get("width"))
        height = _as_int(candidate.get("height"))

        if not _passes_filters(image_url, extension, width, height, base_url, options):
            continue

        image = {
            "url": image_url,
            "host": urlparse(image_url).netloc,
            "format": extension.upper() if extension else "UNKNOWN",
            "width": width,
            "height": height,
            "kind": candidate.get("kind") or "image",
            "alt": (candidate.get("alt") or "").strip()[:140],
            "source": base_url,
        }
        discovered[image_url] = image

        if on_image:
            on_image(image)

        if _reached_image_limit(discovered, options):
            break


def _passes_filters(
    image_url: str,
    extension: str,
    width: int,
    height: int,
    requested_url: str,
    options: ScrapeOptions,
) -> bool:
    if options.same_domain and not _same_host(requested_url, image_url):
        return False

    if options.formats and extension and extension not in options.formats:
        return False

    if options.formats and not extension:
        return False

    if options.min_width and width < options.min_width:
        return False

    if options.min_height and height < options.min_height:
        return False

    return True


def _reached_image_limit(discovered: dict[str, dict[str, Any]], options: ScrapeOptions) -> bool:
    return options.max_images is not None and len(discovered) >= options.max_images


def _absolute_url(raw_url: str | None, base_url: str) -> str | None:
    if not raw_url:
        return None

    cleaned = raw_url.strip().strip("'\"")
    if not cleaned or cleaned.startswith(("data:", "blob:", "javascript:")):
        return None

    absolute = urljoin(base_url, cleaned)
    parsed = urlparse(absolute)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return None

    return parsed._replace(fragment="").geturl()


def _extension_from_url(url: str) -> str:
    path = unquote(urlparse(url).path)
    if "." not in path:
        return ""

    extension = path.rsplit(".", 1)[-1].lower()
    if extension == "jpeg":
        return "jpg"
    return extension if extension in IMAGE_EXTENSIONS else ""


def _same_host(page_url: str, image_url: str) -> bool:
    page_host = urlparse(page_url).netloc.lower().removeprefix("www.")
    image_host = urlparse(image_url).netloc.lower().removeprefix("www.")
    return page_host == image_host


def _page_height(driver: webdriver.Edge) -> int:
    return _as_int(
        driver.execute_script(
            "return Math.max(document.body.scrollHeight, document.documentElement.scrollHeight);"
        )
    )


def _prepare_page_for_discovery(driver: webdriver.Edge) -> None:
    driver.execute_script(
        """
        document.querySelectorAll("img[loading='lazy'], iframe[loading='lazy']").forEach((element) => {
          element.setAttribute("loading", "eager");
        });
        window.dispatchEvent(new Event("scroll"));
        window.dispatchEvent(new Event("resize"));
        """
    )


def _as_int(value: Any) -> int:
    try:
        return max(int(float(value or 0)), 0)
    except (TypeError, ValueError):
        return 0


_DISCOVERY_SCRIPT = """
const includeBackgrounds = arguments[0];
const rows = [];
const imageAttrs = [
  "src",
  "currentSrc",
  "data-src",
  "data-original-src",
  "data-original",
  "data-lazy-src",
  "data-src-large",
  "data-large",
  "data-image",
  "data-img",
  "data-url",
  "data-full",
  "data-bg",
  "data-background",
  "data-background-image",
  "data-thumb",
  "data-thumbnail",
  "data-large_image",
  "data-srcset",
  "srcset"
];

function push(url, kind, element) {
  if (!url || typeof url !== "string") return;
  const value = url.trim();
  if (!value) return;

  const rect = element && element.getBoundingClientRect ? element.getBoundingClientRect() : {};
  rows.push({
    url: value,
    kind,
    alt: element && element.getAttribute ? (element.getAttribute("alt") || element.getAttribute("aria-label") || "") : "",
    width: Math.round((element && (element.naturalWidth || element.videoWidth)) || rect.width || 0),
    height: Math.round((element && (element.naturalHeight || element.videoHeight)) || rect.height || 0)
  });
}

function pushSrcset(srcset, kind, element) {
  if (!srcset || typeof srcset !== "string") return;
  srcset.split(",").forEach((item) => {
    const candidate = item.trim().split(/\\s+/)[0];
    push(candidate, kind, element);
  });
}

document.querySelectorAll("img").forEach((img) => {
  push(img.currentSrc, "current image", img);
  imageAttrs.forEach((attr) => {
    const value = img.getAttribute(attr);
    if (!value) return;
    if (attr.toLowerCase().includes("srcset")) {
      pushSrcset(value, "responsive image", img);
    } else {
      push(value, "image", img);
    }
  });
});

document.querySelectorAll("source").forEach((source) => {
  pushSrcset(source.getAttribute("srcset"), "picture source", source);
  pushSrcset(source.getAttribute("data-srcset"), "picture source", source);
});

document.querySelectorAll("video[poster]").forEach((video) => {
  push(video.getAttribute("poster"), "video poster", video);
});

document.querySelectorAll("a[href]").forEach((anchor) => {
  const href = anchor.getAttribute("href");
  if (/\\.(jpe?g|png|gif|webp|avif|bmp|svg)(\\?|#|$)/i.test(href || "")) {
    push(href, "linked file", anchor);
  }
});

document.querySelectorAll("meta[property='og:image'], meta[property='og:image:secure_url'], meta[name='twitter:image'], meta[itemprop='image']").forEach((meta) => {
  push(meta.getAttribute("content"), "metadata image", meta);
});

document.querySelectorAll("link[href]").forEach((link) => {
  const rel = (link.getAttribute("rel") || "").toLowerCase();
  const asValue = (link.getAttribute("as") || "").toLowerCase();
  if (rel.includes("image_src") || rel.includes("icon") || asValue === "image") {
    push(link.getAttribute("href"), "linked metadata", link);
  }
});

function walkJson(value) {
  if (!value) return;
  if (typeof value === "string") {
    if (/\\.(jpe?g|png|gif|webp|avif|bmp|svg)(\\?|#|$)/i.test(value)) {
      push(value, "structured data", null);
    }
    return;
  }
  if (Array.isArray(value)) {
    value.forEach(walkJson);
    return;
  }
  if (typeof value === "object") {
    Object.entries(value).forEach(([key, child]) => {
      if (/image|thumbnail|contentUrl/i.test(key)) {
        walkJson(child);
      } else if (typeof child === "object") {
        walkJson(child);
      }
    });
  }
}

document.querySelectorAll("script[type='application/ld+json']").forEach((script) => {
  try {
    walkJson(JSON.parse(script.textContent || ""));
  } catch {}
});

if (window.performance && performance.getEntriesByType) {
  performance.getEntriesByType("resource").forEach((entry) => {
    const type = (entry.initiatorType || "").toLowerCase();
    if (["img", "image", "css", "link", "fetch", "xmlhttprequest"].includes(type)) {
      if (/\\.(jpe?g|png|gif|webp|avif|bmp|svg)(\\?|#|$)/i.test(entry.name || "")) {
        push(entry.name, "network resource", null);
      }
    }
  });
}

if (includeBackgrounds) {
  document.querySelectorAll("*").forEach((element) => {
    const style = window.getComputedStyle(element);
    [style.backgroundImage, style.borderImageSource, style.listStyleImage].forEach((value) => {
      if (!value || value === "none") return;
      const matches = value.matchAll(/url\\((['"]?)(.*?)\\1\\)/gi);
      for (const match of matches) {
        push(match[2], "background", element);
      }
    });
  });
}

return rows;
"""
