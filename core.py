from flask import Flask, render_template, request, redirect, url_for, g, session, abort, flash
import sqlite3
from database import connect as connect_db, run_migrations
from datetime import datetime, timezone
from werkzeug.security import generate_password_hash
from werkzeug.middleware.proxy_fix import ProxyFix
import os
import secrets
from dotenv import load_dotenv
from functools import wraps
from PIL import Image, ImageDraw, ImageFont
import warnings
# Reject images that decode to more than ~25 megapixels to prevent decompression-bomb DoS.
# Also promote Pillow's "approaching limit" warning to an exception so we never decode huge images.
Image.MAX_IMAGE_PIXELS = 25_000_000
warnings.simplefilter('error', Image.DecompressionBombWarning)
import markdown
import nh3
import json
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from flask_wtf.csrf import CSRFProtect
import re
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
import pyotp
import time
import random
import unicodedata
from urllib.parse import urlparse


def _verify_totp_no_replay(db, user, code):
    """Verify a TOTP code with replay protection.

    Accepts the current 30s step ± 1, but only when the matching step is
    strictly greater than the last step previously used by this user. The
    matched step is persisted so the same code can never be used twice.
    """
    if not code or not user or not user['totp_secret']:
        return False
    code = code.strip()
    if not code.isdigit():
        return False
    totp = pyotp.TOTP(user['totp_secret'])
    current_step = int(time.time()) // 30
    last_step = user['last_totp_step'] if 'last_totp_step' in user.keys() else 0
    last_step = last_step or 0
    for step in (current_step - 1, current_step, current_step + 1):
        if step <= last_step:
            continue
        if pyotp.utils.strings_equal(totp.at(step * 30), code):
            db.execute('UPDATE authors SET last_totp_step = ? WHERE id = ?', (step, user['id']))
            db.commit()
            return True
    return False


def _safe_redirect(target, fallback):
    """Redirect to target only if it stays on this host; otherwise use fallback.

    Prevents open-redirect / phishing chains via attacker-controlled Referer or
    `next` parameters. Only the path/query of a same-host URL is used, and
    anything browsers could read as another host is rejected: scheme-relative
    ("//evil.com"), backslash tricks ("/\\evil.com") and control characters.
    """
    if target and isinstance(target, str):
        try:
            if '\\' not in target and not any(ord(ch) < 32 for ch in target):
                parsed = urlparse(target)
                same_host = not parsed.netloc or parsed.netloc == request.host
                if parsed.scheme in ('', 'http', 'https') and same_host and parsed.path.startswith('/') \
                        and not parsed.path.startswith('//'):
                    safe = parsed.path
                    if parsed.query:
                        safe += '?' + parsed.query
                    if parsed.fragment:
                        safe += '#' + parsed.fragment
                    return redirect(safe)
        except ValueError:
            pass
    return redirect(fallback)

# Load environment variables
load_dotenv()

# Dummy hash used to keep login response time constant when the email is not found,
# preventing user enumeration via timing analysis (issue #5).
_DUMMY_HASH = generate_password_hash('__dummy_timing_protection__')

app = Flask(__name__)
# Trust proxy headers for real client IP and scheme (1 proxy hop)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)

_SECRET_KEY = os.getenv('SECRET_KEY')
if not _SECRET_KEY or _SECRET_KEY == 'dev-secret-key-change-this':
    raise RuntimeError(
        "SECRET_KEY is not set. Define a strong, random SECRET_KEY in your environment "
        "(e.g. `python -c 'import secrets; print(secrets.token_urlsafe(64))'`)."
    )
app.config['SECRET_KEY'] = _SECRET_KEY
app.config['APP_ID'] = os.getenv('APP_ID', 'multilingual-blog')
app.config['APP_NAME'] = os.getenv('APP_NAME', 'My Multilingual Blog')
# WebAuthn (passkeys). Unset = derive from the request host; set both behind unusual proxies.
app.config['WEBAUTHN_RP_ID'] = os.getenv('WEBAUTHN_RP_ID', '')
app.config['WEBAUTHN_ORIGIN'] = os.getenv('WEBAUTHN_ORIGIN', '')
# CSRF tokens expire after 1 hour (Flask-WTF default).

# Session cookie security
app.config['SESSION_COOKIE_SECURE'] = not app.debug  # HTTPS only in production
app.config['SESSION_COOKIE_HTTPONLY'] = True  # No JavaScript access
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'  # CSRF protection

# Initialize CSRF Protection
csrf = CSRFProtect(app)

# Initialize Rate Limiter
limiter = Limiter(
    get_remote_address,
    app=app,
    default_limits=["200 per day", "50 per hour"],
    storage_uri="memory://"
)

# Add security headers to all responses
def csp_nonce():
    """Per-request CSP nonce, generated lazily so pages without inline scripts skip it."""
    if 'csp_nonce' not in g:
        g.csp_nonce = secrets.token_urlsafe(16)
    return g.csp_nonce


@app.context_processor
def inject_csp_nonce():
    return {'csp_nonce': csp_nonce}


@app.after_request
def add_security_headers(response):
    """Add security headers to prevent XSS, clickjacking, etc."""
    # Scripts: inline <script> blocks need the per-request nonce (templates add it
    # with nonce="{{ csp_nonce() }}"); there is no 'unsafe-inline' and no
    # 'unsafe-eval'. Inline event handlers (onclick=...) are not allowed either;
    # templates use data-* attributes handled by static/js/ui-actions.js.
    # style-src keeps 'unsafe-inline' because of ~70 style="..." attributes; style
    # injection is far less dangerous than script injection.
    nonce = g.get('csp_nonce')
    script_nonce = f"'nonce-{nonce}' " if nonce else ""
    response.headers['Content-Security-Policy'] = (
        "default-src 'self'; "
        f"script-src 'self' {script_nonce}https://cdn.jsdelivr.net https://platform.twitter.com https://stats.mousqueton.io; "
        "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://fonts.googleapis.com https://cdnjs.cloudflare.com https://maxcdn.bootstrapcdn.com; "
        # maxcdn.bootstrapcdn.com is required by EasyMDE: its stylesheet embeds
        # Font Awesome 4.7 @font-face rules that point there.
        "font-src 'self' https://cdn.jsdelivr.net https://fonts.gstatic.com https://cdnjs.cloudflare.com https://maxcdn.bootstrapcdn.com; "
        "img-src 'self' data: https:; "
        "connect-src 'self' https://cdn.jsdelivr.net https://platform.twitter.com https://stats.mousqueton.io; "
        "frame-src https://platform.twitter.com https://www.youtube.com https://www.youtube-nocookie.com; "
        "object-src 'none'; base-uri 'self'; form-action 'self'; "
        "frame-ancestors 'none';"
    )
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['X-Frame-Options'] = 'DENY'
    response.headers['Referrer-Policy'] = 'strict-origin-when-cross-origin'
    response.headers['Permissions-Policy'] = 'geolocation=(), microphone=(), camera=(), payment=()'
    # Force HTTPS (when in production)
    if not app.debug:
        response.headers['Strict-Transport-Security'] = 'max-age=31536000; includeSubDomains'
    return response

# Markdown filter for Jinja2 templates
@app.template_filter('with_nonce')
def with_nonce_filter(html):
    """Add this request's CSP nonce to every <script> tag in admin-supplied HTML.

    Used for the tracking-code setting. That HTML is trusted (only an admin can
    set it), so letting it run is the intended behaviour; without the nonce the
    CSP would block it.
    """
    nonce = csp_nonce()
    return re.sub(r'<script\b(?![^>]*\bnonce=)', f'<script nonce="{nonce}"', html or '', flags=re.I)


@app.template_filter('markdown')
def markdown_filter(text):
    """Convert markdown text to HTML with embed support."""
    if not text:
        return ''
    
    # Process YouTube embeds: [youtube:VIDEO_ID] or full YouTube URLs
    text = re.sub(
        r'\[youtube:([\w-]+)\]',
        r'<div class="embed-responsive embed-responsive-16by9 my-4"><iframe class="embed-responsive-item" src="https://www.youtube.com/embed/\1" allowfullscreen loading="lazy"></iframe></div>',
        text
    )
    text = re.sub(
        r'https?://(?:www\.)?(?:youtube\.com/watch\?v=|youtu\.be/)([\w-]+)',
        r'<div class="embed-responsive embed-responsive-16by9 my-4"><iframe class="embed-responsive-item" src="https://www.youtube.com/embed/\1" allowfullscreen loading="lazy"></iframe></div>',
        text
    )
    
    # Process Twitter/X embeds: [twitter:TWEET_ID] or [x:TWEET_ID]
    text = re.sub(
        r'\[(?:twitter|x):([\w]+)\]',
        r'<blockquote class="twitter-tweet" data-theme="light"><a href="https://twitter.com/x/status/\1"></a></blockquote>',
        text
    )
    # Twitter URLs
    text = re.sub(
        r'https?://(?:twitter\.com|x\.com)/\w+/status/(\d+)',
        r'<blockquote class="twitter-tweet" data-theme="light"><a href="https://twitter.com/x/status/\1"></a></blockquote>',
        text
    )
    
    # Convert markdown to HTML with syntax highlighting
    html = markdown.markdown(text, extensions=[
        'extra',
        'codehilite',
        'nl2br',
        'sane_lists',
        'fenced_code'
    ], extension_configs={
        'codehilite': {
            'css_class': 'highlight',
            'linenums': False
        }
    })
    
    # Add target="_blank" and rel="noopener noreferrer" to all links
    html = re.sub(
        r'<a href=',
        r'<a target="_blank" rel="noopener noreferrer" href=',
        html
    )

    # Sanitize HTML to prevent XSS while preserving embed and formatting tags
    html = nh3.clean(
        html,
        tags={
            "a", "abbr", "b", "blockquote", "br", "caption", "code",
            "del", "div", "em", "h1", "h2", "h3", "h4", "h5", "h6",
            "hr", "i", "iframe", "img", "ins", "li", "ol", "p", "pre",
            "s", "span", "strong", "sub", "sup", "table", "tbody",
            "td", "th", "thead", "tr", "ul",
        },
        attributes={
            "a": {"href", "title", "target"},
            "blockquote": {"class", "data-theme"},
            "code": {"class"},
            "div": {"class"},
            "iframe": {"src", "allowfullscreen", "loading", "class", "frameborder", "width", "height"},
            "img": {"src", "alt", "title", "class", "loading"},
            "pre": {"class"},
            "span": {"class"},
            "table": {"class"},
            "td": {"align", "colspan", "rowspan"},
            "th": {"align", "colspan", "rowspan"},
        },
    )

    return html

# Inline-formatting sanitizer for admin-set strings like blog_subtitle.
# Lets common formatting tags through (<br>, <strong>, <em>, <small>, <span>,
# <a>) but blocks <script>, event handlers, and javascript: URLs even if an
# admin account is compromised.
_SAFE_INLINE_TAGS = {"a", "br", "em", "i", "small", "span", "strong", "b", "u", "sub", "sup"}
_SAFE_INLINE_ATTRS = {
    "a": {"href", "title", "target"},
    "span": {"class"},
}

@app.template_filter('safe_inline')
def safe_inline_filter(text):
    """Sanitize an admin-set string while preserving inline HTML formatting."""
    if not text:
        return ''
    return nh3.clean(str(text), tags=_SAFE_INLINE_TAGS, attributes=_SAFE_INLINE_ATTRS)


# Word count filter for Jinja2 templates
@app.template_filter('wordcount')
def wordcount_filter(text):
    """Count words in text."""
    if not text:
        return 0
    # Remove HTML tags and count words
    clean_text = re.sub('<[^<]+?>', '', text)
    return len(clean_text.split())

# Supported languages
LANGUAGES = {
    'en': {'name': 'English', 'flag': '🇬🇧'},
    'fr': {'name': 'Français', 'flag': '🇫🇷'},
    'de': {'name': 'Deutsch', 'flag': '🇩🇪'}
}

DEFAULT_LANGUAGE = os.getenv('DEFAULT_LANGUAGE', 'en')


def canonical_lang(value):
    """Return the matching key of LANGUAGES, or DEFAULT_LANGUAGE.

    The result always comes from our own table, never from the request, so it is
    safe to put in cookies and redirects.
    """
    return next((code for code in LANGUAGES if code == value), DEFAULT_LANGUAGE)
DATABASE_PATH = os.getenv('DATABASE_PATH', 'blog.db')
SCHEDULER_INTERVAL = int(os.getenv('SCHEDULER_INTERVAL', '5'))

# Load translations
TRANSLATIONS = {}
LOCALES_DIR = os.path.join(os.path.dirname(__file__), 'locales')

def load_translations():
    """Load all translation files."""
    global TRANSLATIONS
    
    # Ensure English is always available as fallback
    TRANSLATIONS['en'] = {}
    
    for lang_code in LANGUAGES.keys():
        locale_file = os.path.join(LOCALES_DIR, f'{lang_code}.json')
        try:
            with open(locale_file, 'r', encoding='utf-8') as f:
                TRANSLATIONS[lang_code] = json.load(f)
                print(f"✓ Loaded translations for: {lang_code}")
        except FileNotFoundError:
            print(f"⚠️  Warning: Translation file not found: {locale_file}")
            if lang_code != 'en':
                TRANSLATIONS[lang_code] = {}
        except json.JSONDecodeError as e:
            print(f"❌ Error loading {locale_file}: {e}")
            if lang_code != 'en':
                TRANSLATIONS[lang_code] = {}
    
    # Verify English translations loaded successfully
    if not TRANSLATIONS.get('en'):
        print(f"❌ Critical: English translations not loaded! Application may not work correctly.")
    
    print(f"📚 Loaded {len(TRANSLATIONS)} language(s): {', '.join(TRANSLATIONS.keys())}")

# Load translations on startup
load_translations()

# File upload configuration
UPLOAD_FOLDER = os.path.join('static', 'authors')
ALLOWED_EXTENSIONS = {'png', 'jpg', 'jpeg', 'gif', 'webp', 'pdf'}
MAX_FILE_SIZE = 20 * 1024 * 1024  # 20MB

# Create upload folders if they don't exist
os.makedirs(UPLOAD_FOLDER, exist_ok=True)
os.makedirs(os.path.join('static', 'uploads'), exist_ok=True)

app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER
app.config['MAX_CONTENT_LENGTH'] = MAX_FILE_SIZE

def allowed_file(filename):
    """Check if file extension is allowed."""
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS

def _safe_open_image(source):
    """Open an image from a file path or stream, refusing decompression bombs.

    Raises ValueError (caller should flash an error and abort) when the source
    is not a valid image, exceeds Image.MAX_IMAGE_PIXELS, or fails Pillow's
    integrity verification.
    """
    try:
        img = Image.open(source)
        # Force header decode now so format/size are populated before we re-open.
        img.load()
        return img
    except (Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise ValueError('Image too large (decompression-bomb protection)')
    except Exception as e:
        raise ValueError(f'Invalid image: {e}')


def _prepare_image(img, max_width=None, max_size=None):
    """Flatten transparency and optionally resize an image, returning an RGB copy."""
    if img.mode == 'P':
        img = img.convert('RGBA')
    if img.mode in ('RGBA', 'LA'):
        background = Image.new('RGB', img.size, (255, 255, 255))
        background.paste(img, mask=img.split()[-1])
        img = background
    elif img.mode != 'RGB':
        img = img.convert('RGB')
    if max_size:
        img.thumbnail(max_size, Image.Resampling.LANCZOS)
    elif max_width and img.width > max_width:
        img = img.resize(
            (max_width, int(img.height * max_width / img.width)),
            Image.Resampling.LANCZOS
        )
    return img

def _save_webp(img, filepath, quality=85):
    """Save a Pillow image as WebP with the given quality."""
    img.save(filepath, 'WEBP', quality=quality, method=4)


# ---------------------------------------------------------------------------
# OG image generation
# ---------------------------------------------------------------------------
_OG_DIR = os.path.join('static', 'uploads', 'og')

# Ordered list of font paths to try (macOS, Linux, bundled)
_FONT_CANDIDATES = [
    os.path.join('static', 'fonts', 'Inter-Bold.ttf'),
    os.path.join('static', 'fonts', 'Inter.ttf'),
    # macOS
    '/System/Library/Fonts/Supplemental/Arial Bold.ttf',
    '/Library/Fonts/Arial Bold.ttf',
    '/System/Library/Fonts/Helvetica.ttc',
    # Linux
    '/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf',
    '/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf',
    '/usr/share/fonts/truetype/freefont/FreeSansBold.ttf',
]


def _get_font(size: int):
    """Return the best available TrueType font at the requested size."""
    for path in _FONT_CANDIDATES:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                continue
    # Pillow ≥10.1 built-in scalable fallback
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _generate_og_image(title: str, site_name: str, output_path: str):
    """
    Create a 1200×630 OG social-card image: gradient background + wrapped title.
    Saved as PNG to *output_path*.
    """
    W, H = 1200, 630
    MARGIN = 90
    # Gradient: indigo-600 (#4f46e5) → violet-600 (#7c3aed)
    C1, C2 = (79, 70, 229), (124, 58, 237)

    img = Image.new('RGB', (W, H))
    draw = ImageDraw.Draw(img)

    # Horizontal gradient
    for x in range(W):
        t = x / W
        color = tuple(int(C1[i] + (C2[i] - C1[i]) * t) for i in range(3))
        draw.line([(x, 0), (x, H)], fill=color)

    # Subtle white decorative circle (top-right)
    draw.ellipse([(900, -160), (1360, 300)], fill=(255, 255, 255, 0) if False else None,
                 outline=(255, 255, 255, 0) if False else None)
    # Use a semi-transparent overlay rectangle at bottom for the site name strip
    draw.rectangle([(0, H - 90), (W, H)], fill=(0, 0, 0))
    # White accent line above the strip
    draw.rectangle([(0, H - 92), (W, H - 90)], fill=(255, 255, 255))

    # ---- Title text (centered, word-wrapped, max 3 lines) ----
    title_font = _get_font(72)
    max_w = W - MARGIN * 2
    words = title.split()
    lines, current = [], ''
    for word in words:
        test = (current + ' ' + word).strip()
        bbox = draw.textbbox((0, 0), test, font=title_font)
        if bbox[2] > max_w and current:
            lines.append(current)
            current = word
        else:
            current = test
    if current:
        lines.append(current)
    if len(lines) > 3:
        lines = lines[:3]
        lines[-1] = lines[-1].rstrip() + '\u2026'  # ellipsis

    lh = draw.textbbox((0, 0), 'Ag', font=title_font)[3] + 16
    total_h = lh * len(lines)
    # Vertically centered in the upper ~540 px (leaving room for the strip)
    y0 = (H - 90 - total_h) // 2

    for i, line in enumerate(lines):
        bbox = draw.textbbox((0, 0), line, font=title_font)
        x = (W - (bbox[2] - bbox[0])) // 2
        y = y0 + i * lh
        # Drop shadow
        draw.text((x + 3, y + 3), line, font=title_font, fill=(30, 20, 100))
        # White text
        draw.text((x, y), line, font=title_font, fill=(255, 255, 255))

    # ---- Site name in the bottom strip ----
    if site_name:
        name_font = _get_font(30)
        bbox = draw.textbbox((0, 0), site_name, font=name_font)
        x = (W - (bbox[2] - bbox[0])) // 2
        draw.text((x, H - 68), site_name, font=name_font, fill=(200, 195, 255))

    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    img.save(output_path, 'PNG', optimize=True)


def get_og_image_url(entity_type: str, entity_id: int, title: str,
                     updated_at: str | None = None) -> str:
    """
    Return the URL of a cached OG image, generating it on the fly if needed.
    *entity_type* is 'post' or 'page'.
    Re-generates when the cached file is older than *updated_at*.
    """
    filename = f'{entity_type}_{entity_id}.png'
    filepath = os.path.join(_OG_DIR, filename)

    needs_regen = not os.path.exists(filepath)
    if not needs_regen and updated_at:
        try:
            file_mtime = os.path.getmtime(filepath)
            post_mtime = datetime.fromisoformat(updated_at).timestamp()
            needs_regen = post_mtime > file_mtime
        except Exception:
            pass

    if needs_regen:
        try:
            site_name = get_setting('blog_title', '')
            _generate_og_image(title, site_name, filepath)
        except Exception as e:
            print(f'OG image generation error: {e}')
            return ''

    return url_for('static', filename=f'uploads/og/{filename}', _external=True)


def save_author_image(file, author_id):
    """Save and optimize author profile image as WebP."""
    if not file or file.filename == '':
        return None
    if not allowed_file(file.filename):
        return None
    try:
        img = _prepare_image(_safe_open_image(file.stream), max_size=(400, 400))
        filename = f'author_{author_id}.webp'
        filepath = os.path.join(app.config['UPLOAD_FOLDER'], filename)
        _save_webp(img, filepath)
        return filename
    except Exception as e:
        print(f"Error saving image: {e}")
        return None

def get_setting(key, default=None):
    """Get a setting value by key."""
    try:
        db = get_db()
        setting = db.execute('SELECT value FROM settings WHERE key = ?', (key,)).fetchone()
        return setting['value'] if setting else default
    except Exception:
        return default

def set_setting(key, value):
    """Set a setting value."""
    try:
        db = get_db()
        db.execute('''
            INSERT INTO settings (key, value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=?
        ''', (key, value, datetime.now().isoformat(), datetime.now().isoformat()))
        db.commit()
        return True
    except Exception as e:
        print(f"Error setting: {e}")
        return False

def get_disclaimer_page(lang):
    """Return published disclaimer page info for a language if configured."""
    slug = get_setting(f'disclaimer_page_{lang}', '')
    if not slug:
        return None
    try:
        db = get_db()
        page = db.execute('''
            SELECT title, slug
            FROM pages
            WHERE language = ? AND slug = ? AND status = 'published'
        ''', (lang, slug)).fetchone()
        if page:
            return {
                'title': page['title'],
                'slug': page['slug'],
                'url': url_for('page_detail', lang=lang, slug=page['slug'])
            }
    except Exception as e:
        print(f"Error fetching disclaimer page for {lang}: {e}")
    return None

def normalize_slug(value):
    """Normalize titles/slugs by stripping accents and special chars.

    Handles French and German diacritics (é, è, à, ç, ä, ö, ü, ß -> ss, etc.).
    """
    if not value:
        return ''
    value = value.strip().lower()
    replacements = {
        'ß': 'ss', 'ä': 'a', 'ö': 'o', 'ü': 'u', 'Ä': 'a', 'Ö': 'o', 'Ü': 'u',
        'é': 'e', 'è': 'e', 'ê': 'e', 'ë': 'e',
        'à': 'a', 'â': 'a', 'á': 'a',
        'ç': 'c',
        'î': 'i', 'ï': 'i', 'ì': 'i', 'í': 'i',
        'ô': 'o', 'ò': 'o', 'ó': 'o',
        'ù': 'u', 'û': 'u', 'ú': 'u',
        'ÿ': 'y'
    }
    for src, tgt in replacements.items():
        value = value.replace(src, tgt)
    # Strip remaining accents
    value = ''.join(c for c in unicodedata.normalize('NFKD', value) if not unicodedata.combining(c))
    # Keep alphanumerics and hyphens
    value = re.sub(r'[^a-z0-9]+', '-', value)
    value = value.strip('-')
    return value or 'post'

def generate_captcha(lang):
    """Generate a simple addition captcha using number words per language."""
    translations = TRANSLATIONS.get(lang, TRANSLATIONS.get('en', {}))
    lang_words = translations.get('contact', {}).get('captcha_numbers')
    if not lang_words:
        lang_words = ['Zero', 'One', 'Two', 'Three', 'Four', 'Five', 'Six', 'Seven', 'Eight', 'Nine']
    a = random.randint(1, 4)
    b = random.randint(1, 5)
    prompt = f"{lang_words[a]} + {lang_words[b]} ="
    return prompt, a + b

def get_unread_contact_count():
    """Return count of unread contact messages."""
    try:
        db = get_db()
        row = db.execute('SELECT COUNT(*) as c FROM contact_messages WHERE is_read = 0').fetchone()
        return row['c'] if row else 0
    except Exception as e:
        print(f"Error counting contact messages: {e}")
        return 0

def get_pending_comment_count():
    """Return count of comments awaiting approval."""
    try:
        db = get_db()
        row = db.execute("SELECT COUNT(*) as c FROM comments WHERE status = 'pending'").fetchone()
        return row['c'] if row else 0
    except Exception as e:
        print(f"Error counting pending comments: {e}")
        return 0

@app.context_processor
def inject_global_settings():
    """Inject commonly used settings and translations into all templates."""
    # Try to get language from template context, then URL, then g.language, then cookie, then default
    # Use lang from g, then URL, then cookie, then default
    current_lang = getattr(g, 'language', None)
    if not current_lang:
        path_parts = request.path.strip('/').split('/')
        if path_parts and path_parts[0] in TRANSLATIONS:
            current_lang = path_parts[0]
    if not current_lang:
        current_lang = request.cookies.get('preferred_language')
    if not current_lang or current_lang not in TRANSLATIONS:
        current_lang = 'en'
    translations = TRANSLATIONS.get(current_lang, TRANSLATIONS.get('en', {}))
    blog_title = get_setting(f'blog_title_{current_lang}') or get_setting('blog_title_en') or 'My Blog'
    return {
        'global_favicon': get_setting('favicon', 'favicon.ico'),
        'global_template_css': get_setting('template_css', 'default.css'),
        'analytics_code': get_setting('analytics_code', ''),
        'blog_title': blog_title,
        't': translations,
        'lang': current_lang,
        'disclaimer_page': get_disclaimer_page(current_lang),
        'contact_unread_count': get_unread_contact_count() if session.get('is_admin') else 0,
        'comment_pending_count': get_pending_comment_count() if session.get('is_admin') else 0
    }

def get_enabled_languages():
    """Get dictionary of enabled languages based on settings."""
    enabled = {}
    for code in LANGUAGES.keys():
        setting_key = f'enabled_lang_{code}'
        if get_setting(setting_key, 'on') == 'on':
            enabled[code] = LANGUAGES[code]
    # Ensure at least one language is enabled
    if not enabled:
        enabled = {'en': LANGUAGES['en']}
    return enabled

# Statistics Helper Functions
def get_post_view_count(post_id):
    """Get total view count for a post."""
    db = get_db()
    result = db.execute('SELECT COUNT(*) as count FROM post_views WHERE post_id = ?', (post_id,)).fetchone()
    return result['count'] if result else 0

def get_most_viewed_posts(limit=10, lang=None):
    """Get most viewed posts with their view counts."""
    db = get_db()
    query = '''
        SELECT p.id, p.title, p.slug, p.language, p.author, 
               COUNT(pv.id) as views
        FROM posts p
        LEFT JOIN post_views pv ON p.id = pv.post_id
        WHERE p.status = 'published'
    '''
    params = []
    
    if lang:
        query += ' AND p.language = ?'
        params.append(lang)
    
    query += ' GROUP BY p.id ORDER BY views DESC LIMIT ?'
    params.append(limit)
    
    return db.execute(query, params).fetchall()

def get_top_helpful_posts(limit=10):
    """Get top posts by helpful reactions."""
    db = get_db()
    query = '''
        SELECT p.id, p.title, p.slug, p.language, p.author,
               COUNT(CASE WHEN r.reaction_type = 'helpful' THEN 1 END) as helpful_count,
               COUNT(CASE WHEN r.reaction_type = 'not_helpful' THEN 1 END) as not_helpful_count,
               COUNT(r.id) as total_reactions
        FROM posts p
        LEFT JOIN reactions r ON p.id = r.post_id
        WHERE p.status = 'published'
        GROUP BY p.id
        HAVING helpful_count > 0
        ORDER BY helpful_count DESC
        LIMIT ?
    '''
    return db.execute(query, (limit,)).fetchall()

def get_top_not_helpful_posts(limit=10):
    """Get top posts by not helpful reactions."""
    db = get_db()
    query = '''
        SELECT p.id, p.title, p.slug, p.language, p.author,
               COUNT(CASE WHEN r.reaction_type = 'helpful' THEN 1 END) as helpful_count,
               COUNT(CASE WHEN r.reaction_type = 'not_helpful' THEN 1 END) as not_helpful_count,
               COUNT(r.id) as total_reactions
        FROM posts p
        LEFT JOIN reactions r ON p.id = r.post_id
        WHERE p.status = 'published'
        GROUP BY p.id
        HAVING not_helpful_count > 0
        ORDER BY not_helpful_count DESC
        LIMIT ?
    '''
    return db.execute(query, (limit,)).fetchall()

def _host_in(referrer, *domains):
    """True if the referrer URL's host is one of `domains` or a subdomain of one.

    Substring checks were wrong: 'x.com' matched netflix.com and 't.co' matched
    microsoft.com, and a crafted Referer could claim to be any search engine.
    """
    try:
        host = (urlparse(referrer if '//' in referrer else '//' + referrer).hostname or '').lower()
    except ValueError:
        return False
    return any(host == d or host.endswith('.' + d) for d in domains)


def get_traffic_sources(days=30):
    """Get traffic sources for the last N days."""
    db = get_db()
    
    query = '''
        SELECT referrer, COUNT(*) as count
        FROM post_views
        WHERE viewed_at >= datetime('now', '-' || ? || ' days')
        GROUP BY referrer
        ORDER BY count DESC
    '''
    
    results = db.execute(query, (days,)).fetchall()
    
    # Categorize referrers
    from collections import defaultdict
    sources = defaultdict(int)
    other_details = []  # Track individual 'Other' referrers
    
    for row in results:
        referrer = row['referrer'] or 'direct'
        
        if 'google' in referrer.lower():
            sources['Google'] += row['count']
        elif _host_in(referrer, 'bing.com'):
            sources['Bing'] += row['count']
        elif 'yahoo' in referrer.lower():
            sources['Yahoo'] += row['count']
        elif 'facebook' in referrer.lower():
            sources['Facebook'] += row['count']
        elif 'twitter' in referrer.lower() or _host_in(referrer, 'x.com', 't.co'):
            sources['Twitter/X'] += row['count']
        elif 'linkedin' in referrer.lower() or 'lnkd.in' in referrer.lower():
            sources['LinkedIn'] += row['count']
        elif 'bsky.app' in referrer.lower():
            sources['Bluesky'] += row['count']
        elif _host_in(referrer, 'yandex.ru', 'yandex.com'):
            sources['Yandex'] += row['count']
        elif _host_in(referrer, 'ecosia.org'):
            sources['Ecosia'] += row['count']
        elif 'duckduckgo' in referrer.lower():
            sources['DuckDuckGo'] += row['count']
        elif 'baidu' in referrer.lower():
            sources['Baidu'] += row['count']
        elif referrer == 'direct':
            sources['Direct'] += row['count']
        else:
            sources['Other'] += row['count']
            other_details.append({'referrer': referrer, 'count': row['count']})
    
    # Sort other_details by count and keep only top 10
    other_details_sorted = sorted(other_details, key=lambda x: x['count'], reverse=True)[:10]
    
    return {
        'sources': dict(sorted(sources.items(), key=lambda x: x[1], reverse=True)),
        'other_details': other_details_sorted
    }

def get_reading_patterns(days=30):
    """Get hourly distribution of views for the last N days."""
    db = get_db()
    
    query = '''
        SELECT strftime('%H', viewed_at) as hour, COUNT(*) as count
        FROM post_views
        WHERE viewed_at >= datetime('now', '-' || ? || ' days')
        GROUP BY hour
        ORDER BY hour
    '''
    
    results = db.execute(query, (days,)).fetchall()
    
    # Create hourly data (0-23)
    patterns = {str(i).zfill(2): 0 for i in range(24)}
    for row in results:
        if row['hour']:
            patterns[row['hour']] = row['count']
    
    return patterns


def get_dashboard_summary(lang=None):
    """Get overall statistics summary."""
    db = get_db()
    
    query = 'SELECT COUNT(*) as total FROM post_views'
    if lang:
        query += ' WHERE language = ?'
        total_views = db.execute(query, (lang,)).fetchone()['total']
    else:
        total_views = db.execute(query).fetchone()['total']
    
    # Get today's views
    today_query = '''
        SELECT COUNT(*) as count FROM post_views
        WHERE DATE(viewed_at) = DATE('now')
    '''
    if lang:
        today_query += ' AND language = ?'
        today_views = db.execute(today_query, (lang,)).fetchone()['count']
    else:
        today_views = db.execute(today_query).fetchone()['count']
    
    # Get last 30 days views
    last_30_days_query = '''
        SELECT COUNT(*) as count FROM post_views
        WHERE DATE(viewed_at) >= DATE('now', '-30 days')
    '''
    if lang:
        last_30_days_query += ' AND language = ?'
        last_30_days_views = db.execute(last_30_days_query, (lang,)).fetchone()['count']
    else:
        last_30_days_views = db.execute(last_30_days_query).fetchone()['count']
    
    return {
        'total_views': total_views,
        'today_views': today_views,
        'last_30_days_views': last_30_days_views
    }

def migrate_database():
    """Add missing columns to existing database."""
    try:
        conn = connect_db(DATABASE_PATH)
        cursor = conn.cursor()
        
        # Check if profile_image column exists in authors table
        cursor.execute("PRAGMA table_info(authors)")
        columns = [row[1] for row in cursor.fetchall()]
        
        if 'profile_image' not in columns:
            cursor.execute("ALTER TABLE authors ADD COLUMN profile_image TEXT")
            conn.commit()
            print("✓ Added profile_image column to authors table")
        
        if 'totp_secret' not in columns:
            cursor.execute("ALTER TABLE authors ADD COLUMN totp_secret TEXT")
            conn.commit()
            print("✓ Added totp_secret column to authors table")
        
        if 'totp_enabled' not in columns:
            cursor.execute("ALTER TABLE authors ADD COLUMN totp_enabled INTEGER DEFAULT 0")
            conn.commit()
            print("✓ Added totp_enabled column to authors table")

        if 'last_totp_step' not in columns:
            cursor.execute("ALTER TABLE authors ADD COLUMN last_totp_step INTEGER DEFAULT 0")
            conn.commit()
            print("✓ Added last_totp_step column to authors table")
        
        # Check if featured_image column exists in posts table
        cursor.execute("PRAGMA table_info(posts)")
        posts_columns = [row[1] for row in cursor.fetchall()]
        
        if 'featured_image' not in posts_columns:
            cursor.execute("ALTER TABLE posts ADD COLUMN featured_image TEXT")
            conn.commit()
            print("✓ Added featured_image column to posts table")
        
        if 'share_token' not in posts_columns:
            cursor.execute("ALTER TABLE posts ADD COLUMN share_token TEXT")
            conn.commit()
            print("✓ Added share_token column to posts table")

        if 'enable_comments' not in posts_columns:
            cursor.execute("ALTER TABLE posts ADD COLUMN enable_comments INTEGER DEFAULT 0")
            conn.commit()
            print("✓ Added enable_comments column to posts table")
        
        # Create settings table if it doesn't exist
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS settings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                key TEXT NOT NULL UNIQUE,
                value TEXT,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        # Create pages table if it doesn't exist
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS pages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                slug TEXT NOT NULL,
                content TEXT NOT NULL,
                language TEXT NOT NULL CHECK(language IN ('en', 'fr', 'de')),
                status TEXT NOT NULL CHECK(status IN ('draft', 'published', 'scheduled')),
                publish_date DATETIME NOT NULL,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                author TEXT,
                share_token TEXT,
                UNIQUE(slug, language),
                FOREIGN KEY(author) REFERENCES authors(name)
            )
        ''')

        cursor.execute('''
            CREATE INDEX IF NOT EXISTS idx_pages_language_status 
            ON pages(language, status, publish_date)
        ''')
        conn.commit()

        # Add/remove columns in pages table if it already existed
        cursor.execute("PRAGMA table_info(pages)")
        pages_columns = [row[1] for row in cursor.fetchall()]

        if 'share_token' not in pages_columns:
            cursor.execute("ALTER TABLE pages ADD COLUMN share_token TEXT")
            conn.commit()
            print("✓ Added share_token column to pages table")

        if 'author' not in pages_columns:
            cursor.execute("ALTER TABLE pages ADD COLUMN author TEXT")
            conn.commit()
            print("✓ Added author column to pages table")

        # Contact messages table
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS contact_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                email TEXT NOT NULL,
                subject TEXT,
                message TEXT NOT NULL,
                language TEXT NOT NULL CHECK(language IN ('en', 'fr', 'de')),
                is_read INTEGER DEFAULT 0,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        cursor.execute('''
            CREATE INDEX IF NOT EXISTS idx_contact_messages_lang_read
            ON contact_messages(language, is_read, created_at DESC)
        ''')

        # Comments table
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS comments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                post_id INTEGER NOT NULL,
                parent_id INTEGER,
                author_name TEXT NOT NULL,
                content TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('pending', 'approved', 'rejected')) DEFAULT 'pending',
                language TEXT NOT NULL CHECK(language IN ('en', 'fr', 'de')),
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(post_id) REFERENCES posts(id) ON DELETE CASCADE,
                FOREIGN KEY(parent_id) REFERENCES comments(id) ON DELETE CASCADE
            )
        ''')
        cursor.execute('''
            CREATE INDEX IF NOT EXISTS idx_comments_post_status
            ON comments(post_id, status, created_at DESC)
        ''')
        cursor.execute('''
            CREATE INDEX IF NOT EXISTS idx_comments_parent
            ON comments(parent_id)
        ''')

        # Reactions table
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS reactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                post_id INTEGER NOT NULL,
                reaction_type TEXT NOT NULL CHECK(reaction_type IN ('helpful', 'not_helpful')),
                ip_address TEXT NOT NULL,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(post_id) REFERENCES posts(id) ON DELETE CASCADE,
                UNIQUE(post_id, ip_address)
            )
        ''')
        cursor.execute('''
            CREATE INDEX IF NOT EXISTS idx_reactions_post
            ON reactions(post_id, reaction_type)
        ''')

        # Remove deprecated excerpt column by recreating table without it
        if 'excerpt' in pages_columns:
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS pages_new (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    slug TEXT NOT NULL,
                    content TEXT NOT NULL,
                    language TEXT NOT NULL CHECK(language IN ('en', 'fr', 'de')),
                    status TEXT NOT NULL CHECK(status IN ('draft', 'published', 'scheduled')),
                    publish_date DATETIME NOT NULL,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                    author TEXT,
                    share_token TEXT,
                    UNIQUE(slug, language),
                    FOREIGN KEY(author) REFERENCES authors(name)
                )
            ''')

            cursor.execute('''
                INSERT INTO pages_new (id, title, slug, content, language, status, publish_date, created_at, updated_at, author, share_token)
                SELECT id, title, slug, content, language, status, publish_date, created_at, updated_at, author, share_token
                FROM pages
            ''')

            cursor.execute('DROP TABLE pages')
            cursor.execute('ALTER TABLE pages_new RENAME TO pages')
            cursor.execute('CREATE INDEX IF NOT EXISTS idx_pages_language_status ON pages(language, status, publish_date)')
            conn.commit()
            print("✓ Removed deprecated excerpt column from pages table")

        conn.commit()

        # FTS5 full-text search index
        try:
            cursor.execute('''
                CREATE VIRTUAL TABLE IF NOT EXISTS posts_fts USING fts5(
                    title,
                    content,
                    excerpt,
                    content='posts',
                    content_rowid='id',
                    tokenize='unicode61'
                )
            ''')
            # Triggers to keep the FTS index in sync with the posts table
            cursor.execute('''
                CREATE TRIGGER IF NOT EXISTS posts_fts_ai
                AFTER INSERT ON posts BEGIN
                    INSERT INTO posts_fts(rowid, title, content, excerpt)
                    VALUES (new.id, new.title, new.content, COALESCE(new.excerpt, ''));
                END
            ''')
            cursor.execute('''
                CREATE TRIGGER IF NOT EXISTS posts_fts_au
                AFTER UPDATE ON posts BEGIN
                    INSERT INTO posts_fts(posts_fts, rowid, title, content, excerpt)
                    VALUES ('delete', old.id, old.title, old.content, COALESCE(old.excerpt, ''));
                    INSERT INTO posts_fts(rowid, title, content, excerpt)
                    VALUES (new.id, new.title, new.content, COALESCE(new.excerpt, ''));
                END
            ''')
            cursor.execute('''
                CREATE TRIGGER IF NOT EXISTS posts_fts_ad
                AFTER DELETE ON posts BEGIN
                    INSERT INTO posts_fts(posts_fts, rowid, title, content, excerpt)
                    VALUES ('delete', old.id, old.title, old.content, COALESCE(old.excerpt, ''));
                END
            ''')
            # Rebuild the FTS index from `posts`. This is the canonical
            # populate path for an external-content FTS5 table and is also
            # self-healing if posts and the index drift out of sync. We
            # cannot use SELECT COUNT(*) FROM posts_fts to detect emptiness
            # because external-content tables read counts from `posts`.
            cursor.execute("INSERT INTO posts_fts(posts_fts) VALUES('rebuild')")
            conn.commit()
            print("✓ FTS5 full-text search index ready")
        except Exception as fts_err:
            print(f"FTS5 not available, will fall back to LIKE search: {fts_err}")

        conn.close()
    except Exception as e:
        print(f"Migration info: {e}")

def _fts_query(text: str) -> str:
    """Convert user input into a safe FTS5 MATCH expression.

    Each word becomes a prefix match (word*) and they are ANDed together,
    so all words must appear somewhere in the document.
    """
    words = re.findall(r'\w+', text, re.UNICODE)
    if not words:
        return ''
    return ' '.join(f'{w}*' for w in words)


def calculate_reading_time(text):
    """Calculate reading time in minutes based on word count.
    Average reading speed: 200 words per minute."""
    if not text:
        return 1
    # Remove HTML tags for accurate word count
    import re
    clean_text = re.sub('<[^<]+?>', '', text)
    word_count = len(clean_text.split())
    reading_time = max(1, round(word_count / 200))
    return reading_time

# Comment anti-spam tuning
COMMENT_MIN_FILL_SECONDS = 3
COMMENT_MAX_FORM_AGE_SECONDS = 24 * 3600
COMMENT_MAX_LINKS = 1
COMMENT_LINK_RE = re.compile(r'(?:https?://|www\.)\S+', re.IGNORECASE)

def clean_comment_content(text):
    """Strip HTML/markdown-like syntax so only plain text and emojis remain."""
    if not text:
        return ''
    # Remove HTML tags
    cleaned = re.sub(r'<[^<>]+>', '', text)  # [^<>] keeps matching linear on inputs like '<<<<<'
    # Drop common markdown control characters
    cleaned = re.sub(r'[`*_#~>|]', '', cleaned)
    # Normalize whitespace and trim length
    cleaned = re.sub(r'[\r\t]+', ' ', cleaned)
    cleaned = re.sub(r'\n{3,}', '\n\n', cleaned)
    return cleaned.strip()

def build_comment_tree(rows):
    """Return a parent->children mapping for approved comments."""
    tree = {}
    for row in rows:
        parent_id = row.get('parent_id')
        tree.setdefault(parent_id, []).append(row)
    return tree

def get_db():
    """Get database connection."""
    if 'db' not in g:
        g.db = connect_db(DATABASE_PATH, sqlite3.Row)
    return g.db

# --- Admin session and account-lockout policy --------------------------------
ADMIN_IDLE_TIMEOUT_SECONDS = int(os.environ.get('ADMIN_IDLE_TIMEOUT_MINUTES', '30')) * 60
LOGIN_MAX_FAILURES = int(os.environ.get('LOGIN_MAX_FAILURES', '5'))
LOGIN_LOCK_SECONDS = int(os.environ.get('LOGIN_LOCK_MINUTES', '15')) * 60


def start_session(user):
    """Replace the session with a fresh logged-in one (prevents session fixation)."""
    session.clear()
    session['user_id'] = user['id']
    session['user_name'] = user['name']
    session['user_email'] = user['email']
    session['is_admin'] = bool(int(user['is_admin']))
    session['last_seen'] = int(time.time())


def is_locked(user):
    return bool(user and (user['locked_until'] or 0) > time.time())


def record_failed_login(db, user_id):
    """Count a failed password/2FA attempt; lock the account after too many."""
    row = db.execute('SELECT failed_logins FROM authors WHERE id = ?', (user_id,)).fetchone()
    failures = ((row['failed_logins'] if row else 0) or 0) + 1
    locked_until = 0
    if failures >= LOGIN_MAX_FAILURES:
        locked_until = int(time.time()) + LOGIN_LOCK_SECONDS
        failures = 0
        app.logger.warning("Account %s locked for %ss after repeated failed logins",
                           user_id, LOGIN_LOCK_SECONDS)
    db.execute('UPDATE authors SET failed_logins = ?, locked_until = ? WHERE id = ?',
               (failures, locked_until, user_id))
    db.commit()


def clear_failed_logins(db, user_id):
    db.execute('UPDATE authors SET failed_logins = 0, locked_until = 0 WHERE id = ?', (user_id,))
    db.commit()


@app.before_request
def validate_admin_session():
    """Re-check a logged-in session against the database on every request.

    Without this a cookie stays valid after the account is deleted or demoted,
    and never expires while the browser stays open. Name, email and admin flag
    are refreshed from the database so a demotion applies immediately.
    """
    if 'user_id' not in session or request.path.startswith('/static'):
        return
    now = int(time.time())
    if now - session.get('last_seen', 0) > ADMIN_IDLE_TIMEOUT_SECONDS:
        session.clear()
        if request.path.startswith('/admin'):
            flash('Your session expired. Please log in again.', 'error')
            return redirect(url_for('admin_login'))
        return
    user = get_db().execute('SELECT * FROM authors WHERE id = ?', (session['user_id'],)).fetchone()
    if user is None or is_locked(user):
        session.clear()
        if request.path.startswith('/admin'):
            return redirect(url_for('admin_login'))
        return
    session['user_name'] = user['name']
    session['user_email'] = user['email']
    session['is_admin'] = bool(int(user['is_admin']))
    session['last_seen'] = now


def login_required(f):
    """Decorator to require login for admin routes."""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'user_id' not in session:
            return redirect(url_for('admin_login'))
        return f(*args, **kwargs)
    return decorated_function


def admin_required(f):
    """Decorator to require admin privileges."""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'user_id' not in session:
            return redirect(url_for('admin_login'))
        if not session.get('is_admin'):
            abort(403)
        return f(*args, **kwargs)
    return decorated_function

@app.teardown_appcontext
def close_db(error):
    """Close database connection."""
    db = g.pop('db', None)
    if db is not None:
        db.close()

def send_email(to_email, subject, body):
    """Send an email using SMTP configuration from .env"""
    smtp_host = os.getenv('SMTP_HOST', 'localhost')
    smtp_port = int(os.getenv('SMTP_PORT', '25'))
    smtp_login = os.getenv('SMTP_LOGIN', '')
    smtp_password = os.getenv('SMTP_PASSWORD', '')
    smtp_from = os.getenv('SMTP_FROM', 'no-reply@example.com')
    
    if not to_email:
        print("No recipient email address provided")
        return False
    
    try:
        msg = MIMEMultipart('alternative')
        msg['Subject'] = subject
        msg['From'] = smtp_from
        msg['To'] = to_email
        
        msg.attach(MIMEText(body, 'html'))
        
        with smtplib.SMTP(smtp_host, smtp_port) as server:
            if smtp_login and smtp_password:
                server.starttls()
                server.login(smtp_login, smtp_password)
            server.send_message(msg)
        
        print(f"Email sent to {to_email}")
        return True
    except Exception as e:
        print(f"Error sending email to {to_email}: {e}")
        return False


def update_scheduled_posts():
    """Update scheduled posts to published if their publish date has passed."""
    try:
        conn = connect_db(DATABASE_PATH, sqlite3.Row)
        cursor = conn.cursor()
        
        now = datetime.now(timezone.utc).isoformat()
        print(f"⏰ Scheduler check (UTC) at {now}")
        
        # Fetch scheduled posts that need to be published
        # Use datetime() for proper comparison regardless of format variations
        cursor.execute('''
            SELECT p.id, p.title, p.slug, p.language, p.author, a.email, a.name as author_name
            FROM posts p
            LEFT JOIN authors a ON p.author = a.name
            WHERE p.status = 'scheduled' AND datetime(p.publish_date) <= datetime('now')
        ''')
        
        posts_to_publish = cursor.fetchall()
        print(f"📋 Found {len(posts_to_publish)} post(s) ready to publish")
        
        # Update posts to published
        cursor.execute('''
            UPDATE posts 
            SET status = 'published', updated_at = ? 
            WHERE status = 'scheduled' AND datetime(publish_date) <= datetime('now')
        ''', (now,))
        
        posts_updated = cursor.rowcount

        # Publish scheduled pages
        cursor.execute('''
            SELECT id, title, slug, language
            FROM pages
            WHERE status = 'scheduled' AND datetime(publish_date) <= datetime('now')
        ''')
        cursor.fetchall()

        cursor.execute('''
            UPDATE pages
            SET status = 'published', updated_at = ?
            WHERE status = 'scheduled' AND datetime(publish_date) <= datetime('now')
        ''', (now,))

        pages_updated = cursor.rowcount

        conn.commit()
        conn.close()
        
        # Send email notifications to authors
        if posts_updated > 0:
            print(f"✅ Updated {posts_updated} scheduled post(s) to published at {now}")
            # Get base URL from environment or use default
            base_url = os.getenv('BASE_URL', 'http://localhost:5001')
            for post in posts_to_publish:
                if post['email']:
                    post_url = f"{base_url}/{post['language']}/post/{post['slug']}"
                    subject = f"Your post '{post['title']}' has been published"
                    body = f"""
                    <html>
                      <body>
                        <h2>Post Published</h2>
                        <p>Hello {post['author_name']},</p>
                        <p>Your scheduled post <strong>{post['title']}</strong> has been automatically published.</p>
                        <p><a href=\"{post_url}\">View your post</a></p>
                        <br>
                        <p>Best regards,<br>{app.config['APP_NAME']}</p>
                      </body>
                    </html>
                    """
                    send_email(post['email'], subject, body)
        else:
            print(f"⏰ No scheduled posts to publish at {now}")

        # Print future scheduled posts (not yet ready to publish)
        conn = connect_db(DATABASE_PATH, sqlite3.Row)
        cursor = conn.cursor()
        cursor.execute('''
            SELECT title, author, publish_date FROM posts
            WHERE status = 'scheduled' AND datetime(publish_date) > datetime('now')
            ORDER BY publish_date ASC
        ''')
        future_posts = cursor.fetchall()
        if future_posts:
            print("\n📅 Future scheduled posts:")
            for post in future_posts:
                print(f"  - {post['title']} (by {post['author']}, {post['publish_date']})")
            print()
        else:
            print("📅 No future scheduled posts.")

        if pages_updated > 0:
            print(f"✅ Updated {pages_updated} scheduled page(s) to published at {now}")
        else:
            print(f"⏰ No scheduled pages to publish at {now}")
    except Exception as e:
        print(f"❌ Error in scheduled post publishing: {e}")
        import traceback
        traceback.print_exc()

def purge_old_views():
    """Background task to delete post_views older than 30 days."""
    try:
        conn = connect_db(DATABASE_PATH)
        cursor = conn.cursor()
        
        cursor.execute('''
            DELETE FROM post_views
            WHERE viewed_at < datetime('now', '-30 days')
        ''')
        
        deleted_count = cursor.rowcount
        conn.commit()
        conn.close()
        
        if deleted_count > 0:
            print(f"🧹 Purged {deleted_count} post_views entries older than 30 days")
    except Exception as e:
        print(f"❌ Error purging old views: {e}")

# Run database migrations on app startup
_FTS5_AVAILABLE = False

with app.app_context():
    try:
        migrate_database()
        run_migrations(DATABASE_PATH)
        # Add featured column if it doesn't exist
        db = get_db()
        try:
            db.execute("ALTER TABLE posts ADD COLUMN featured INTEGER DEFAULT 0")
            db.commit()
            print("Added 'featured' column to posts table")
        except sqlite3.OperationalError:
            # Column already exists
            pass
        # Verify FTS5 is functional
        try:
            db.execute("SELECT COUNT(*) FROM posts_fts")
            _FTS5_AVAILABLE = True
        except Exception:
            _FTS5_AVAILABLE = False
    except Exception as e:
        print(f"Migration error: {e}")

@app.before_request
def before_request():
    """Handle language detection and routing with English fallback."""
    # Skip for static files, SEO files, admin/api routes, set-language route, and preview links
    if (request.path.startswith('/static') or
        request.path.startswith('/set-language') or
        request.path.startswith('/admin') or
        request.path.startswith('/api/') or
        request.path.startswith('/preview/') or
        request.path in ['/sitemap.xml', '/robots.txt', '/rss', '/rss/', '/healthz']):
        return
    
    # Check if path starts with language code
    path_parts = request.path.strip('/').split('/')
    if path_parts and path_parts[0] in LANGUAGES:
        g.language = path_parts[0]
    else:
        # Check cookie, fallback to English if invalid
        lang_cookie = request.cookies.get('preferred_language')
        if lang_cookie and lang_cookie in LANGUAGES:
            g.language = lang_cookie
        else:
            # Always fallback to English if no valid language found
            g.language = 'en'
        
        # Redirect to language-specific URL if not already there
        if not path_parts or path_parts[0] not in LANGUAGES:
            return redirect(url_for('index', lang=g.language))


def get_reaction_counts(post_id):
    """Get reaction counts for a post."""
    db = get_db()
    helpful = db.execute(
        'SELECT COUNT(*) as count FROM reactions WHERE post_id = ? AND reaction_type = ?',
        (post_id, 'helpful')
    ).fetchone()['count']
    
    not_helpful = db.execute(
        'SELECT COUNT(*) as count FROM reactions WHERE post_id = ? AND reaction_type = ?',
        (post_id, 'not_helpful')
    ).fetchone()['count']
    
    return {'helpful': helpful, 'not_helpful': not_helpful}


def get_user_reaction(post_id, ip_address):
    """Get user's reaction for a post (if any)."""
    db = get_db()
    reaction = db.execute(
        'SELECT reaction_type FROM reactions WHERE post_id = ? AND ip_address = ?',
        (post_id, ip_address)
    ).fetchone()
    
    return reaction['reaction_type'] if reaction else None


@app.errorhandler(404)
def page_not_found(e):
    """404 error handler."""
    enabled_languages = get_enabled_languages()
    lang = getattr(g, 'language', DEFAULT_LANGUAGE)
    # Fall back to the first enabled language if the requested one is disabled
    if lang not in enabled_languages:
        lang = next(iter(enabled_languages.keys()), DEFAULT_LANGUAGE)
    # Try to get language-specific title, fall back to English, then to default
    blog_name = get_setting(f'blog_title_{lang}') or get_setting('blog_title_en') or 'My Blog'
    return render_template('404.html', lang=lang, languages=enabled_languages, blog_name=blog_name), 404

@app.errorhandler(429)
def ratelimit_handler(e):
    """429 Too Many Requests error handler."""
    enabled_languages = get_enabled_languages()
    lang = getattr(g, 'language', DEFAULT_LANGUAGE)
    # Fall back to the first enabled language if the requested one is disabled
    if lang not in enabled_languages:
        lang = next(iter(enabled_languages.keys()), DEFAULT_LANGUAGE)
    # Try to get language-specific title, fall back to English, then to default
    blog_name = get_setting(f'blog_title_{lang}') or get_setting('blog_title_en') or 'My Blog'
    return render_template('429.html', lang=lang, languages=enabled_languages, blog_name=blog_name), 429


# ==================== ADMIN ROUTES ====================


