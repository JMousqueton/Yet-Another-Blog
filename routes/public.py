"""Public pages: home, posts, pages, comments, feeds, sitemap, previews."""
import pytz
import re
import time
from datetime import datetime
from feedgen.feed import FeedGenerator
from flask import Response, abort, current_app, flash, g, jsonify, make_response, redirect, render_template, request, session, url_for
from markupsafe import escape as html_escape
from core import (
    canonical_lang,
    COMMENT_LINK_RE,
    COMMENT_MAX_FORM_AGE_SECONDS,
    COMMENT_MAX_LINKS,
    COMMENT_MIN_FILL_SECONDS,
    DEFAULT_LANGUAGE,
    LANGUAGES,
    TRANSLATIONS,
    _FTS5_AVAILABLE,
    _fts_query,
    app,
    build_comment_tree,
    calculate_reading_time,
    clean_comment_content,
    generate_captcha,
    get_db,
    get_enabled_languages,
    get_og_image_url,
    get_post_view_count,
    get_reaction_counts,
    get_setting,
    get_user_reaction,
    limiter,
    send_email,
)


@app.route('/')
def root():
    """Root redirect to default language."""
    lang = request.cookies.get('preferred_language', DEFAULT_LANGUAGE)
    return redirect(url_for('index', lang=lang))


@app.route('/healthz')
@limiter.exempt
def healthz():
    """Liveness/readiness probe for monitors and deploy scripts.

    Returns 200 when the app can answer a database query and 503 when it cannot.
    It reveals nothing beyond coarse status words, and is exempt from rate limits
    so frequent polling is never throttled.
    """
    try:
        get_db().execute('SELECT 1 FROM settings LIMIT 1').fetchone()
        database = 'ok'
    except Exception:
        app.logger.exception('Health check: database unavailable')
        database = 'error'

    scheduler = current_app.extensions.get('scheduler')
    if scheduler is None:
        job_runner = 'disabled'
    else:
        job_runner = 'running' if scheduler.running else 'stopped'

    healthy = database == 'ok'
    response = jsonify({'status': 'ok' if healthy else 'error', 'database': database, 'scheduler': job_runner})
    response.status_code = 200 if healthy else 503
    response.headers['Cache-Control'] = 'no-store'
    return response


@app.route('/<lang>')
@app.route('/<lang>/page/<int:page>')
@limiter.limit("30 per minute")  # Rate limit search queries
def index(lang, page=1):
    """Blog home page with pagination."""
    if lang not in LANGUAGES:
        return redirect(url_for('index', lang=DEFAULT_LANGUAGE))
    
    # Check if language is enabled
    enabled_languages = get_enabled_languages()
    if lang not in enabled_languages:
        abort(404)
    
    g.language = lang
    meta_description = get_setting(f'blog_description_{lang}', get_setting('blog_description_en', ''))
    blog_title = get_setting(f'blog_title_{lang}', get_setting('blog_title', 'My Blog'))
    blog_subtitle = get_setting(f'blog_subtitle_{lang}', get_setting('blog_subtitle_en', ''))
    meta_title = blog_title
    meta_url = request.url
    template_css = get_setting('template_css', 'default.css')
    db = get_db()
    
    # Check for search query
    search_query = request.args.get('q', '').strip()
    
    # Pagination settings
    posts_per_page = 10
    offset = (page - 1) * posts_per_page
    
    # Get published posts for this language
    now = datetime.now().isoformat()
    
    # Get featured posts for homepage (not paginated)
    featured_posts = []
    if page == 1:  # Only show featured posts on first page
        featured_posts_raw = db.execute('''
            SELECT * FROM posts 
            WHERE language = ? AND status = 'published' AND publish_date <= ? AND featured = 1
            ORDER BY publish_date DESC
            LIMIT 3
        ''', (lang, now)).fetchall()
        
        for post in featured_posts_raw:
            post_dict = dict(post)
            post_dict['reading_time'] = calculate_reading_time(post_dict['content'])
            post_dict['view_count'] = get_post_view_count(post_dict['id'])
            featured_posts.append(post_dict)
    
    if search_query:
        fts_q = _fts_query(search_query)
        if fts_q and _FTS5_AVAILABLE:
            # FTS5: fast ranked full-text search
            total_count = db.execute('''
                SELECT COUNT(*) as count
                FROM posts_fts f
                JOIN posts p ON p.id = f.rowid
                WHERE posts_fts MATCH ?
                  AND p.language = ? AND p.status = 'published' AND p.publish_date <= ?
            ''', (fts_q, lang, now)).fetchone()['count']

            posts = db.execute('''
                SELECT p.*
                FROM posts_fts f
                JOIN posts p ON p.id = f.rowid
                WHERE posts_fts MATCH ?
                  AND p.language = ? AND p.status = 'published' AND p.publish_date <= ?
                ORDER BY bm25(posts_fts)
                LIMIT ? OFFSET ?
            ''', (fts_q, lang, now, posts_per_page, offset)).fetchall()
        else:
            # Fallback: LIKE search
            total_count = db.execute('''
                SELECT COUNT(*) as count FROM posts
                WHERE language = ? AND status = 'published' AND publish_date <= ?
                  AND (title LIKE ? OR content LIKE ?)
            ''', (lang, now, f'%{search_query}%', f'%{search_query}%')).fetchone()['count']

            posts = db.execute('''
                SELECT * FROM posts
                WHERE language = ? AND status = 'published' AND publish_date <= ?
                  AND (title LIKE ? OR content LIKE ?)
                ORDER BY publish_date DESC
                LIMIT ? OFFSET ?
            ''', (lang, now, f'%{search_query}%', f'%{search_query}%', posts_per_page, offset)).fetchall()
    else:
        # Count total posts for pagination
        total_count = db.execute('''
            SELECT COUNT(*) as count FROM posts 
            WHERE language = ? AND status = 'published' AND publish_date <= ?
        ''', (lang, now)).fetchone()['count']
        
        posts = db.execute('''
            SELECT * FROM posts 
            WHERE language = ? AND status = 'published' AND publish_date <= ?
            ORDER BY publish_date DESC
            LIMIT ? OFFSET ?
        ''', (lang, now, posts_per_page, offset)).fetchall()
    
    # Calculate pagination info
    total_pages = (total_count + posts_per_page - 1) // posts_per_page
    has_prev = page > 1
    has_next = page < total_pages
    prev_page = page - 1 if has_prev else None
    next_page = page + 1 if has_next else None
    
    # Add reading time and view count to each post
    posts_with_reading_time = []
    for post in posts:
        post_dict = dict(post)
        post_dict['reading_time'] = calculate_reading_time(post_dict['content'])
        post_dict['view_count'] = get_post_view_count(post_dict['id'])
        posts_with_reading_time.append(post_dict)
    
    return render_template('index.html', 
                         posts=posts_with_reading_time,
                         featured_posts=featured_posts,
                         lang=lang, 
                         languages=get_enabled_languages(), 
                         search_query=search_query,
                         current_page=page,
                         total_pages=total_pages,
                         has_prev=has_prev,
                         has_next=has_next,
                         prev_page=prev_page,
                         next_page=next_page,
                         total_count=total_count,
                         meta_description=meta_description,
                         meta_keywords=get_setting(f'meta_keywords_{lang}', ''),
                         meta_title=meta_title,
                         meta_url=meta_url,
                         meta_type='website',
                         template_css=template_css,
                         blog_title=blog_title,
                         blog_subtitle=blog_subtitle,
                         max=max,
                         min=min)


@app.route('/api/search-suggest')
@limiter.limit("60 per minute")
def search_suggest():
    """Return up to 6 post suggestions as JSON for the autocomplete dropdown."""
    q = request.args.get('q', '').strip()
    lang = request.args.get('lang', DEFAULT_LANGUAGE)

    if len(q) < 2:
        return jsonify([])
    if lang not in LANGUAGES:
        lang = DEFAULT_LANGUAGE

    db = get_db()
    now = datetime.now().isoformat()

    try:
        if _FTS5_AVAILABLE:
            fts_q = _fts_query(q)
            if not fts_q:
                return jsonify([])
            rows = db.execute('''
                SELECT p.title, p.slug
                FROM posts_fts f
                JOIN posts p ON p.id = f.rowid
                WHERE posts_fts MATCH ?
                  AND p.language = ? AND p.status = 'published' AND p.publish_date <= ?
                ORDER BY bm25(posts_fts)
                LIMIT 6
            ''', (fts_q, lang, now)).fetchall()
        else:
            rows = db.execute('''
                SELECT title, slug FROM posts
                WHERE language = ? AND status = 'published' AND publish_date <= ?
                  AND title LIKE ?
                ORDER BY publish_date DESC
                LIMIT 6
            ''', (lang, now, f'%{q}%')).fetchall()

        return jsonify([{'title': r['title'], 'slug': r['slug']} for r in rows])
    except Exception:
        return jsonify([])


@app.route('/<lang>/post/<slug>')
def post_detail(lang, slug):
    """Individual post page."""
    if lang not in LANGUAGES:
        return redirect(url_for('index', lang=DEFAULT_LANGUAGE))
    
    # Check if language is enabled
    enabled_languages = get_enabled_languages()
    if lang not in enabled_languages:
        abort(404)
    
    # Auto-set language cookie if not already set
    has_language_cookie = request.cookies.get('preferred_language')
    g.language = lang
    meta_description = get_setting(f'blog_description_{lang}', get_setting('blog_description_en', ''))
    blog_title = get_setting(f'blog_title_{lang}', get_setting('blog_title', 'My Blog'))
    blog_subtitle = get_setting(f'blog_subtitle_{lang}', get_setting('blog_subtitle_en', ''))
    meta_url = request.url
    template_css = get_setting('template_css', 'default.css')
    db = get_db()
    
    # Get post
    now = datetime.now().isoformat()
    post = db.execute('''
        SELECT * FROM posts 
        WHERE language = ? AND slug = ? AND status = 'published' AND publish_date <= ?
    ''', (lang, slug, now)).fetchone()
    
    if not post:
        return render_template('404.html', lang=lang, languages=get_enabled_languages(), meta_description=meta_description, meta_title=blog_title, meta_url=meta_url, meta_type='article'), 404

    # Calculate reading time
    post = dict(post)
    post['reading_time'] = calculate_reading_time(post['content'])
    post['view_count'] = get_post_view_count(post['id'])
    page_meta_description = post.get('excerpt') or meta_description
    meta_title = f"{post['title']} - {blog_title}" if blog_title else post['title']
    if post.get('featured_image'):
        meta_image = url_for('static', filename=f"uploads/{post['featured_image']}", _external=True)
    else:
        meta_image = get_og_image_url('post', post['id'], post['title'], post.get('updated_at')) or None

    # Comments (only if globally enabled and post allows it)
    comments_enabled_global = get_setting('enable_comments', 'off') == 'on'
    allow_comments = bool(comments_enabled_global and post.get('enable_comments'))
    approved_comments = []
    comment_tree = {}
    if allow_comments:
        approved_comments = db.execute('''
            SELECT id, post_id, parent_id, author_name, content, created_at
            FROM comments
            WHERE post_id = ? AND status = 'approved'
            ORDER BY created_at ASC
        ''', (post['id'],)).fetchall()
        approved_comments = [dict(c) for c in approved_comments]
        comment_tree = build_comment_tree(approved_comments)
    
    # Get author information if available
    author_info = None
    if post.get('author'):
        author_info = db.execute('SELECT * FROM authors WHERE name = ?', (post['author'],)).fetchone()
    
    # Get previous post (older)
    prev_post = db.execute('''
        SELECT id, title, slug FROM posts
        WHERE language = ? AND status = 'published' AND publish_date <= ? AND publish_date < ?
        ORDER BY publish_date DESC
        LIMIT 1
    ''', (lang, now, post['publish_date'])).fetchone()
    
    # Get next post (newer)
    next_post = db.execute('''
        SELECT id, title, slug FROM posts
        WHERE language = ? AND status = 'published' AND publish_date <= ? AND publish_date > ?
        ORDER BY publish_date ASC
        LIMIT 1
    ''', (lang, now, post['publish_date'])).fetchone()
    
    # Track view for statistics (skip internal referrals like julien.io)
    try:
        referrer = request.referrer or 'direct'
        if 'julien.io' not in (referrer or '').lower():
            user_agent = request.headers.get('User-Agent', 'unknown')
            db.execute('''
                INSERT INTO post_views (post_id, post_slug, language, referrer, user_agent, viewed_at)
                VALUES (?, ?, ?, ?, ?, ?)
            ''', (post['id'], slug, lang, referrer, user_agent, datetime.now().isoformat()))
            db.commit()
    except Exception as e:
        print(f"Error tracking view: {e}")
    
    # Generate captcha for comment form if comments enabled
    captcha_prompt = None
    if allow_comments:
        prompt, answer = generate_captcha(lang)
        session['comment_captcha_prompt'] = prompt
        session['comment_captcha_answer'] = answer
        session['comment_form_ts'] = time.time()
        captcha_prompt = prompt
    
    # Get reaction counts and user's reaction
    reaction_counts = get_reaction_counts(post['id'])
    # ProxyFix(x_for=1) already populates request.remote_addr from the trusted
    # proxy; reading X-Forwarded-For directly would let any client spoof their IP.
    ip_address = request.remote_addr
    user_reaction = get_user_reaction(post['id'], ip_address)
    
    author_tag = TRANSLATIONS.get(lang, TRANSLATIONS['en']).get('post', {}).get('author_label', 'Author')
    # Get prefilled values from query params if present
    author_name_prefill = request.args.get('author_name', '')
    content_prefill = request.args.get('content', '')
    response = make_response(render_template('post.html', 
                         post=post, 
                         author=author_info,
                         prev_post=prev_post,
                         next_post=next_post,
                         allow_comments=allow_comments,
                         comment_tree=comment_tree,
                         comments_count=len(approved_comments),
                         comments_enabled_global=comments_enabled_global,
                         captcha_prompt=captcha_prompt,
                         reaction_counts=reaction_counts,
                         user_reaction=user_reaction,
                         lang=lang, 
                         languages=get_enabled_languages(), 
                         meta_description=page_meta_description,
                         meta_keywords=get_setting(f'meta_keywords_{lang}', ''),
                         meta_title=meta_title,
                         meta_url=meta_url,
                         meta_image=meta_image,
                         meta_type='article',
                         template_css=template_css,
                         blog_title=blog_title,
                         blog_subtitle=blog_subtitle,
                         author_tag=author_tag,
                         author_name_prefill=author_name_prefill,
                         content_prefill=content_prefill))
    
    # Set language cookie if not already set
    if not has_language_cookie:
        response.set_cookie('preferred_language', canonical_lang(lang), max_age=365*24*60*60)  # 1 year
    
    return response


@app.route('/<lang>/post/<slug>/comment', methods=['POST'])
@limiter.limit('5 per minute')
@limiter.limit('20 per hour')
def submit_comment(lang, slug):
    # List of unauthorized names (case-insensitive)
    UNAUTHORIZED_NAMES = [
            'admin', 'author', 'auteur', 'administrateur',
            'julien', 'julien mousqueton', 'mousqueton', 'root'
    ]
    """Handle public comment submissions with moderation and threading."""
    if lang not in LANGUAGES:
        abort(404)

    g.language = lang
    translations = TRANSLATIONS.get(lang, TRANSLATIONS.get('en', {}))
    comment_copy = translations.get('comments', {}) if isinstance(translations, dict) else {}

    def msg(key, default):
        return comment_copy.get(key, default) if isinstance(comment_copy, dict) else default

    # Respect global setting
    if get_setting('enable_comments', 'off') != 'on':
        flash(msg('disabled', 'Comments are disabled for this blog.'), 'error')
        return redirect(url_for('post_detail', lang=lang, slug=slug) + '#comments')

    db = get_db()
    now_iso = datetime.now().isoformat()
    post = db.execute('''
        SELECT * FROM posts 
        WHERE language = ? AND slug = ? AND status = 'published' AND publish_date <= ?
    ''', (lang, slug, now_iso)).fetchone()

    if not post:
        flash(msg('disabled', 'Comments are disabled for this post.'), 'error')
        return redirect(url_for('post_detail', lang=lang, slug=slug))

    post = dict(post)
    if not post.get('enable_comments'):
        flash(msg('disabled', 'Comments are disabled for this post.'), 'error')
        return redirect(url_for('post_detail', lang=lang, slug=slug))

    # Use admin name if logged in
    if session.get('is_admin') and session.get('user_name'):
        author_name = session['user_name']
    else:
        author_name = (request.form.get('author_name') or '').strip()
    content_raw = request.form.get('content') or ''
    parent_id_raw = request.form.get('parent_id')
    captcha_input = request.form.get('captcha_answer', '').strip()
    # Captcha is single-use: pop it so one solved answer can't be replayed by a bot.
    expected = session.pop('comment_captcha_answer', None)
    form_ts = session.pop('comment_form_ts', None)

    if not session.get('is_admin'):
        back = url_for('post_detail', lang=lang, slug=slug) + '#comments'

        # Honeypot: humans never see this field. Pretend success so bots don't adapt.
        if (request.form.get('website') or '').strip():
            flash(msg('submitted', 'Thank you! Your comment is awaiting moderation.'), 'success')
            return redirect(back)

        # Time trap: bots submit instantly (or replay a stale form).
        elapsed = time.time() - form_ts if isinstance(form_ts, (int, float)) else None
        if elapsed is None or elapsed < COMMENT_MIN_FILL_SECONDS or elapsed > COMMENT_MAX_FORM_AGE_SECONDS:
            flash(msg('error_spam', 'Your comment looks automated. Please wait a few seconds and try again.'), 'error')
            return redirect(back)

        # Link spam: legitimate comments rarely need more than one link.
        if len(COMMENT_LINK_RE.findall(content_raw)) > COMMENT_MAX_LINKS:
            flash(msg('error_links', 'Too many links in your comment.'), 'error')
            return redirect(back)

    # Validate captcha only for non-admin users
    if not session.get('is_admin'):
        if not (captcha_input.isdigit() and expected is not None and int(captcha_input) == expected):
            flash(msg('error_captcha', 'Captcha is incorrect. Please try again.'), 'error')
            return redirect(url_for('post_detail', lang=lang, slug=slug, author_name=author_name, content=content_raw) + '#comments')


    # Check for unauthorized names and allowed characters (only for non-logged-in users)
    import re
    allowed_name_re = re.compile(r'^[A-Za-z0-9\- ]+$')
    if not session.get('is_admin'):
        if (
            not author_name or
            not content_raw.strip() or
            author_name.lower() in [n.lower() for n in UNAUTHORIZED_NAMES] or
            not allowed_name_re.match(author_name)
        ):
            unauthorized_msg = comment_copy.get('error_unauthorized_name', 'This name is not allowed. Please choose another name.')
            flash(unauthorized_msg, 'error')
            return redirect(url_for('post_detail', lang=lang, slug=slug, author_name=author_name, content=content_raw) + '#comments')
    else:
        if not author_name or not content_raw.strip():
            flash(msg('error_required', 'Name and comment are required.'), 'error')
            return redirect(url_for('post_detail', lang=lang, slug=slug, author_name=author_name, content=content_raw) + '#comments')

    content_clean = clean_comment_content(content_raw)
    if not content_clean:
        flash(msg('error_required', 'Name and comment are required.'), 'error')
        return redirect(url_for('post_detail', lang=lang, slug=slug) + '#comments')

    # Enforce length limit
    if len(content_clean) > 2000:
        content_clean = content_clean[:2000]

    # Validate parent comment belongs to this post and is approved (only reply to visible comments)
    parent_id = None
    if parent_id_raw:
        try:
            candidate_id = int(parent_id_raw)
            parent = db.execute(
                'SELECT id, status FROM comments WHERE id = ? AND post_id = ?',
                (candidate_id, post['id'])
            ).fetchone()
            if parent and parent['status'] == 'approved':
                parent_id = candidate_id
        except ValueError:
            parent_id = None


    # Auto-approve if admin is post author
    status = 'pending'
    if session.get('is_admin') and author_name == post['author']:
        status = 'approved'

    # Prevent duplicate comments: check for same post, author, content, parent, and status 'pending' or 'approved'
    existing = db.execute('''
        SELECT id FROM comments WHERE post_id = ? AND author_name = ? AND content = ? AND IFNULL(parent_id, 0) = IFNULL(?, 0) AND status IN ('pending', 'approved')
    ''', (post['id'], author_name, content_clean, parent_id)).fetchone()
    if existing:
        flash(msg('error_generic', 'Duplicate comment detected.'), 'warning')
    else:
        try:
            db.execute('''
                INSERT INTO comments (post_id, parent_id, author_name, content, status, language, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            ''', (post['id'], parent_id, author_name, content_clean, status, lang, datetime.now().isoformat()))
            db.commit()
            if status == 'approved':
                flash(msg('submitted', 'Thank you! Your comment is published.'), 'success')
            else:
                flash(msg('submitted', 'Thank you! Your comment is awaiting moderation.'), 'success')
        except Exception as e:
            print(f"Error saving comment: {e}")
            flash(msg('error_generic', 'Unable to submit your comment right now.'), 'error')

    return redirect(url_for('post_detail', lang=lang, slug=slug) + '#comments')


@app.route('/<lang>/post/<slug>/react', methods=['POST'])
@limiter.limit('10 per minute')
def submit_reaction(lang, slug):
    """Handle helpful/not_helpful reactions for posts."""
    if lang not in LANGUAGES:
        abort(404)

    g.language = lang
    reaction_type = request.form.get('reaction_type')

    if reaction_type not in ('helpful', 'not_helpful'):
        return jsonify({'success': False, 'error': 'Invalid reaction type'}), 400

    # Check referer for "not_helpful" reactions to prevent abuse
    referer = request.referrer
    if reaction_type == 'not_helpful' and not referer:
        return jsonify({'success': False, 'error': 'Invalid request'}), 403

    db = get_db()
    now_iso = datetime.now().isoformat()
    post = db.execute('''
        SELECT id FROM posts
        WHERE language = ? AND slug = ? AND status = 'published' AND publish_date <= ?
    ''', (lang, slug, now_iso)).fetchone()

    if not post:
        return jsonify({'success': False, 'error': 'Post not found'}), 404

    # Get user's IP address (ProxyFix already trusts X-Forwarded-For from the reverse proxy)
    ip_address = request.remote_addr

    try:
        # Check if user already voted on this post
        existing = db.execute(
            'SELECT reaction_type FROM reactions WHERE post_id = ? AND ip_address = ?',
            (post['id'], ip_address)
        ).fetchone()

        if existing:
            # Update existing reaction if different
            if existing['reaction_type'] != reaction_type:
                db.execute(
                    'UPDATE reactions SET reaction_type = ?, created_at = ? WHERE post_id = ? AND ip_address = ?',
                    (reaction_type, now_iso, post['id'], ip_address)
                )
                db.commit()
        else:
            # Insert new reaction
            db.execute(
                'INSERT INTO reactions (post_id, reaction_type, ip_address, created_at) VALUES (?, ?, ?, ?)',
                (post['id'], reaction_type, ip_address, now_iso)
            )
            db.commit()

        # Get updated counts
        counts = get_reaction_counts(post['id'])
        return jsonify({'success': True, 'counts': counts})

    except Exception as e:
        print(f"Error saving reaction: {e}")
        return jsonify({'success': False, 'error': 'Unable to save reaction'}), 500


@app.route('/<lang>/post/<slug>/amp')
def post_detail_amp(lang, slug):
    """AMP version of individual post page."""
    if lang not in LANGUAGES:
        return redirect(url_for('index', lang=DEFAULT_LANGUAGE))
    
    # Check if language is enabled
    enabled_languages = get_enabled_languages()
    if lang not in enabled_languages:
        abort(404)
    
    g.language = lang
    blog_title = get_setting(f'blog_title_{lang}', get_setting('blog_title', 'My Blog'))
    db = get_db()
    
    # Get post
    now = datetime.now().isoformat()
    post = db.execute('''
        SELECT * FROM posts 
        WHERE language = ? AND slug = ? AND status = 'published' AND publish_date <= ?
    ''', (lang, slug, now)).fetchone()
    
    if not post:
        abort(404)

    # Calculate reading time
    post = dict(post)
    post['reading_time'] = calculate_reading_time(post['content'])
    
    # Get author information if available
    author_info = None
    if post.get('author'):
        author_info = db.execute('SELECT * FROM authors WHERE name = ?', (post['author'],)).fetchone()
    
    return render_template('post_amp.html', 
                         post=post, 
                         author=author_info,
                         lang=lang,
                         blog_title=blog_title)


@app.route('/<lang>/page/<slug>')
def page_detail(lang, slug):
    """Individual page (no author or navigation)."""
    if lang not in LANGUAGES:
        return redirect(url_for('index', lang=DEFAULT_LANGUAGE))
    
    enabled_languages = get_enabled_languages()
    if lang not in enabled_languages:
        abort(404)
    
    has_language_cookie = request.cookies.get('preferred_language')
    g.language = lang
    meta_description = get_setting(f'blog_description_{lang}', get_setting('blog_description_en', ''))
    blog_title = get_setting(f'blog_title_{lang}', get_setting('blog_title', 'My Blog'))
    blog_subtitle = get_setting(f'blog_subtitle_{lang}', get_setting('blog_subtitle_en', ''))
    meta_url = request.url
    template_css = get_setting('template_css', 'default.css')
    db = get_db()
    
    now = datetime.now().isoformat()
    page = db.execute('''
        SELECT * FROM pages 
        WHERE language = ? AND slug = ? AND status = 'published' AND publish_date <= ?
    ''', (lang, slug, now)).fetchone()
    
    if not page:
        return render_template('404.html', lang=lang, languages=get_enabled_languages(), meta_description=meta_description, meta_title=blog_title, meta_url=meta_url, meta_type='website'), 404

    page = dict(page)
    page['reading_time'] = calculate_reading_time(page['content'])
    page_meta_description = (page.get('content')[:160] if page.get('content') else meta_description)
    meta_title = f"{page['title']} - {blog_title}" if blog_title else page['title']
    if page.get('featured_image'):
        meta_image = url_for('static', filename=f"uploads/{page['featured_image']}", _external=True)
    else:
        meta_image = get_og_image_url('page', page['id'], page['title'], page.get('updated_at')) or None

    response = make_response(render_template('page.html',
                         page=page,
                         lang=lang,
                         languages=get_enabled_languages(),
                         meta_description=page_meta_description,
                         meta_keywords=get_setting(f'meta_keywords_{lang}', ''),
                         meta_title=meta_title,
                         meta_url=meta_url,
                         meta_image=meta_image,
                         meta_type='website',
                         template_css=template_css,
                         blog_title=blog_title,
                         blog_subtitle=blog_subtitle))

    if not has_language_cookie:
        response.set_cookie('preferred_language', canonical_lang(lang), max_age=365*24*60*60)
    
    return response


@app.route('/<lang>/page/<slug>/amp')
def page_detail_amp(lang, slug):
    """AMP version of page."""
    if lang not in LANGUAGES:
        return redirect(url_for('index', lang=DEFAULT_LANGUAGE))
    
    enabled_languages = get_enabled_languages()
    if lang not in enabled_languages:
        abort(404)
    
    g.language = lang
    blog_title = get_setting(f'blog_title_{lang}', get_setting('blog_title', 'My Blog'))
    db = get_db()
    
    now = datetime.now().isoformat()
    page = db.execute('''
        SELECT * FROM pages 
        WHERE language = ? AND slug = ? AND status = 'published' AND publish_date <= ?
    ''', (lang, slug, now)).fetchone()
    
    if not page:
        abort(404)

    page = dict(page)
    page['reading_time'] = calculate_reading_time(page['content'])
    
    return render_template('page_amp.html',
                         page=page,
                         lang=lang,
                         blog_title=blog_title)


@app.route('/<lang>/contact', methods=['GET', 'POST'])
@limiter.limit('3 per hour; 10 per day', methods=['POST'])
def contact(lang):
    """Contact form per language, stores messages for admins."""
    if lang not in LANGUAGES:
        return redirect(url_for('index', lang=DEFAULT_LANGUAGE))

    enabled_languages = get_enabled_languages()
    if lang not in enabled_languages:
        abort(404)

    g.language = lang
    db = get_db()

    t_contact = TRANSLATIONS.get(lang, TRANSLATIONS.get('en', {})).get('contact', {})
    error_required = t_contact.get('error_required', 'Please fill in your name, email, and message.')
    success_msg = t_contact.get('success', 'Message sent! We will get back to you soon.')
    error_generic = t_contact.get('error_generic', 'Error sending message.')
    error_captcha = t_contact.get('error_captcha', 'Captcha is incorrect. Please try again.')
    error_promotional_check = t_contact.get('error_promotional_check', 'Please confirm this is not a promotional message.')

    def new_captcha():
        prompt, answer = generate_captcha(lang)
        session['captcha_prompt'] = prompt
        session['captcha_answer'] = answer
        return prompt

    # Generate a fresh captcha when the form is displayed. A POST must be checked against the
    # captcha that was shown, so it is not regenerated until the submission has been judged.
    captcha_prompt = None
    if request.method != 'POST':
        captcha_prompt = new_captcha()

    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        email = request.form.get('email', '').strip()
        subject = request.form.get('subject', '').strip()
        message = request.form.get('message', '').strip()
        captcha_input = request.form.get('captcha_answer', '').strip()
        promotional_check = request.form.get('promotional_check', '').strip()
        expected = session.pop('captcha_answer', None)  # single use

        # Define valid answers based on language
        valid_answers = {'en': 'YES', 'fr': 'OUI', 'de': 'JA'}
        expected_answer = valid_answers.get(lang, 'YES')

        if not (captcha_input.isdigit() and expected is not None and int(captcha_input) == expected):
            flash(error_captcha, 'error')
            captcha_prompt = new_captcha()
        elif not all([name, email, message]):
            flash(error_required, 'error')
            captcha_prompt = new_captcha()
        elif promotional_check.upper() != expected_answer:
            flash(error_promotional_check, 'error')
            captcha_prompt = new_captcha()
        else:
            try:
                db.execute('''
                    INSERT INTO contact_messages (name, email, subject, message, language)
                    VALUES (?, ?, ?, ?, ?)
                ''', (name, email, subject, message, lang))
                db.commit()
                admin_email = (get_setting('admin_email', '') or '').strip()
                if admin_email:
                    email_subject = f"[Contact {lang.upper()}] {subject or 'New message'}"
                    email_body = f"""
                        <p>You have received a new contact message.</p>
                        <ul>
                            <li><strong>Name:</strong> {html_escape(name)}</li>
                            <li><strong>Email:</strong> {html_escape(email)}</li>
                            <li><strong>Language:</strong> {html_escape(lang.upper())}</li>
                            <li><strong>Subject:</strong> {html_escape(subject) if subject else '—'}</li>
                        </ul>
                        <p><strong>Message:</strong></p>
                        <pre style='white-space:pre-wrap;font-family:inherit;'>{html_escape(message)}</pre>
                    """
                    send_email(admin_email, email_subject, email_body)

                flash(success_msg, 'success')
                return redirect(url_for('contact', lang=lang))
            except Exception:
                app.logger.exception("Contact form error")
                flash(error_generic, 'error')
                captcha_prompt = new_captcha()

    meta_description = get_setting(f'blog_description_{lang}', get_setting('blog_description_en', ''))
    blog_title = get_setting(f'blog_title_{lang}', get_setting('blog_title', 'My Blog'))
    blog_subtitle = get_setting(f'blog_subtitle_{lang}', get_setting('blog_subtitle_en', ''))
    meta_title = f"{blog_title} - Contact"
    meta_url = request.url
    template_css = get_setting('template_css', 'default.css')

    return render_template('contact.html',
                         lang=lang,
                         languages=enabled_languages,
                         template_css=template_css,
                         blog_title=blog_title,
                         blog_subtitle=blog_subtitle,
                         meta_title=meta_title,
                         meta_description=meta_description,
                         meta_url=meta_url,
                         meta_type='website',
                         captcha_prompt=captcha_prompt,
                         form_data=request.form if request.method == 'POST' else {})


@app.route('/rss')
@app.route('/rss/')
def rss_feed_default():
    """Generate RSS feed aggregating all enabled languages."""
    enabled_languages = get_enabled_languages()
    if not enabled_languages:
        abort(404)
    lang_codes = list(enabled_languages.keys())

    db = get_db()
    now = datetime.now().isoformat()
    placeholders = ','.join(['?'] * len(lang_codes))

    posts = db.execute(f'''
        SELECT p.*, a.email as author_email FROM posts p
        LEFT JOIN authors a ON p.author = a.name
        WHERE p.language IN ({placeholders}) AND p.status = 'published' AND p.publish_date <= ?
        ORDER BY p.publish_date DESC
        LIMIT 50
    ''', (*lang_codes, now)).fetchall()

    fg = FeedGenerator()
    blog_title = get_setting('blog_title_en') or get_setting('blog_title', 'My Blog') or 'My Blog'
    fg.title(f'{blog_title} - All Languages')
    fg.link(href=request.url_root, rel='alternate')
    blog_subtitle = get_setting('blog_subtitle_en', get_setting('blog_subtitle', ''))
    subtitle_plain = re.sub('<[^<]+?>', '', blog_subtitle) if blog_subtitle else ''
    fg.description(subtitle_plain or 'Latest posts from all enabled languages')
    fg.language('en')
    fg.author({'name': blog_title})

    if posts:
        latest_dt = max(datetime.fromisoformat(p['publish_date']) for p in posts)
        if latest_dt.tzinfo is None:
            latest_dt = latest_dt.replace(tzinfo=pytz.UTC)
        fg.lastBuildDate(latest_dt)
    else:
        fg.lastBuildDate(datetime.now(pytz.UTC))

    for post in posts:
        fe = fg.add_entry()
        fe.title(post['title'])
        fe.link(href=request.url_root + f"{post['language']}/post/{post['slug']}")
        fe.description(post['excerpt'] or post['content'][:200])
        fe.pubDate(datetime.fromisoformat(post['publish_date']).replace(tzinfo=pytz.UTC))
        # Tag entry with language as category
        fe.category({'term': post['language'].upper()})
        if post['author']:
            fe.author({'name': post['author'], 'email': 'noemail@confidential'})
        if post['featured_image']:
            image_url = request.url_root + f"static/uploads/{post['featured_image']}"
            fe.enclosure(url=image_url, length='0', type='image/jpeg')

    rss_bytes = fg.rss_str()
    response = make_response(rss_bytes)
    response.headers['Content-Type'] = 'application/rss+xml; charset=utf-8'
    return response


@app.route('/<lang>/rss')
def rss_feed(lang):
    """Generate RSS feed for the specified language."""
    if lang not in LANGUAGES:
        lang = DEFAULT_LANGUAGE
    
    # Check if language is enabled
    enabled_languages = get_enabled_languages()
    if lang not in enabled_languages:
        abort(404)
    
    db = get_db()
    now = datetime.now().isoformat()
    
    # Get published posts with author email (if available)
    posts = db.execute('''
        SELECT p.*, a.email as author_email FROM posts p
        LEFT JOIN authors a ON p.author = a.name
        WHERE p.language = ? AND p.status = 'published' AND p.publish_date <= ?
        ORDER BY p.publish_date DESC
        LIMIT 20
    ''', (lang, now)).fetchall()
    
    # Create feed
    fg = FeedGenerator()
    blog_title = get_setting(f'blog_title_{lang}') or get_setting('blog_title_en') or 'My Blog'
    fg.title(f'{blog_title} - {LANGUAGES[lang]["name"]}')
    fg.link(href=request.url_root, rel='alternate')
    blog_subtitle = get_setting(f'blog_subtitle_{lang}', get_setting('blog_subtitle_en', ''))
    subtitle_plain = re.sub('<[^<]+?>', '', blog_subtitle) if blog_subtitle else ''
    fg.description(subtitle_plain or f'Latest posts from my multilingual blog in {LANGUAGES[lang]["name"]}')
    fg.language(lang)
    # Feed-level author tag
    fg.author({'name': blog_title})
    # lastBuildDate based on latest publish date, fallback to now
    if posts:
        latest_dt = max(datetime.fromisoformat(p['publish_date']) for p in posts)
        if latest_dt.tzinfo is None:
            latest_dt = latest_dt.replace(tzinfo=pytz.UTC)
        fg.lastBuildDate(latest_dt)
    else:
        fg.lastBuildDate(datetime.now(pytz.UTC))
    
    for post in posts:
        fe = fg.add_entry()
        fe.title(post['title'])
        fe.link(href=request.url_root + f'{lang}/post/{post["slug"]}')
        fe.description(post['excerpt'] or post['content'][:200])
        fe.pubDate(datetime.fromisoformat(post['publish_date']).replace(tzinfo=pytz.UTC))
        if post['author']:
            fe.author({'name': post['author'], 'email': 'noemail@confidential'})
        # Add featured image if available
        if post['featured_image']:
            image_url = request.url_root + f'static/uploads/{post["featured_image"]}'
            fe.enclosure(url=image_url, length='0', type='image/jpeg')
    
    rss_bytes = fg.rss_str()
    response = make_response(rss_bytes)
    response.headers['Content-Type'] = 'application/rss+xml; charset=utf-8'
    return response


@app.route('/set-language/<lang>')
def set_language(lang):
    """Set language preference cookie."""
    if lang not in LANGUAGES:
        lang = DEFAULT_LANGUAGE
    
    # Check if language is enabled
    enabled_languages = get_enabled_languages()
    if lang not in enabled_languages:
        lang = DEFAULT_LANGUAGE
    
    # Redirect directly to the language path
    response = make_response(redirect(url_for('index', lang=canonical_lang(lang))))
    response.set_cookie('preferred_language', canonical_lang(lang), max_age=365*24*60*60)  # 1 year
    return response


@app.route('/robots.txt')
def robots():
    """Serve robots.txt for SEO."""
    enabled_languages = get_enabled_languages().keys()
    lines = ["User-agent: *", "Allow: /"]
    for lang in enabled_languages:
        lines.append(f"Allow: /{lang}/")
        lines.append(f"Allow: /{lang}/rss")
    lines.extend([
        "Disallow: /admin/",
        "Disallow: /set-language/",
        "",
        f"Sitemap: https://{request.host}/sitemap.xml"
    ])
    return Response("\n".join(lines), mimetype='text/plain')


@app.route('/sitemap.xml')
def sitemap():
    """Generate XML sitemap for search engines."""
    db = get_db()
    now = datetime.now().isoformat()
    
    # Get all published posts
    posts = db.execute('''
        SELECT slug, language, updated_at FROM posts 
        WHERE status = 'published' AND publish_date <= ?
        ORDER BY updated_at DESC
    ''', (now,)).fetchall()
    
    # Build sitemap XML using only enabled languages
    sitemap_urls = []
    enabled_languages = get_enabled_languages().keys()
    
    # Add home pages for each enabled language
    for lang in enabled_languages:
        sitemap_urls.append({
            'url': f'https://{request.host}/{lang}',
            'updated': datetime.now().isoformat(),
            'changefreq': 'daily',
            'priority': '1.0'
        })
    
    # Add post URLs only for enabled languages
    for post in posts:
        post_lang = dict(post)['language']
        if post_lang in enabled_languages:
            sitemap_urls.append({
                'url': f'https://{request.host}/{post_lang}/post/{dict(post)["slug"]}',
                'updated': dict(post)['updated_at'],
                'changefreq': 'monthly',
                'priority': '0.9'
            })

    # Add pages
    pages = db.execute('''
        SELECT slug, language, updated_at FROM pages 
        WHERE status = 'published' AND publish_date <= ?
        ORDER BY updated_at DESC
    ''', (now,)).fetchall()

    for page in pages:
        page_lang = dict(page)['language']
        if page_lang in enabled_languages:
            sitemap_urls.append({
                'url': f'https://{request.host}/{page_lang}/page/{dict(page)["slug"]}',
                'updated': dict(page)['updated_at'],
                'changefreq': 'yearly',
                'priority': '0.7'
            })
    
    # Generate XML
    xml = '<?xml version="1.0" encoding="UTF-8"?>\n'
    xml += '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
    
    for entry in sitemap_urls:
        xml += f'  <url>\n'
        xml += f'    <loc>{entry["url"]}</loc>\n'
        xml += f'    <lastmod>{entry["updated"][:10]}</lastmod>\n'
        xml += f'    <changefreq>{entry["changefreq"]}</changefreq>\n'
        xml += f'    <priority>{entry["priority"]}</priority>\n'
        xml += f'  </url>\n'
    
    xml += '</urlset>'
    
    return Response(xml, mimetype='application/xml')


@app.route('/<lang>/author/<author_name>')
def author_profile(lang, author_name):
    """Author profile page."""
    if lang not in LANGUAGES:
        return redirect(url_for('author_profile', lang=DEFAULT_LANGUAGE, author_name=author_name))
    
    # Check if language is enabled
    enabled_languages = get_enabled_languages()
    if lang not in enabled_languages:
        abort(404)
    
    g.language = lang
    meta_description = get_setting(f'blog_description_{lang}', get_setting('blog_description_en', ''))
    blog_title = get_setting(f'blog_title_{lang}', get_setting('blog_title', 'My Blog'))
    meta_url = request.url
    template_css = get_setting('template_css', 'default.css')
    db = get_db()
    
    # Convert URL-friendly name back to actual name (replace hyphens with spaces)
    actual_author_name = author_name.replace('-', ' ')
    
    # Get author info
    author = db.execute('''
        SELECT * FROM authors WHERE name = ?
    ''', (actual_author_name,)).fetchone()
    
    if not author:
        return render_template('404.html', lang=lang, languages=get_enabled_languages(), meta_description=meta_description, meta_title=blog_title, meta_url=meta_url, meta_type='website'), 404
    
    # Get author's published posts in this language
    now = datetime.now().isoformat()
    posts = db.execute('''
        SELECT * FROM posts 
        WHERE author = ? AND language = ? AND status = 'published' AND publish_date <= ?
        ORDER BY publish_date DESC
    ''', (actual_author_name, lang, now)).fetchall()
    
    # Add reading time to posts
    posts_with_reading_time = []
    for post in posts:
        post_dict = dict(post)
        post_dict['reading_time'] = calculate_reading_time(post_dict['content'])
        posts_with_reading_time.append(post_dict)
    
    meta_title = f"Posts by {actual_author_name} - {blog_title}" if blog_title else f"Posts by {actual_author_name}"
    return render_template('author.html', 
                         author=dict(author) if author else None, 
                         posts=posts_with_reading_time,
                         lang=lang, 
                         languages=get_enabled_languages(),
                         meta_description=meta_description,
                         meta_keywords=get_setting(f'meta_keywords_{lang}', ''),
                         meta_title=meta_title,
                         meta_url=meta_url,
                         meta_type='website',
                         template_css=template_css,
                         blog_title=blog_title)


@app.route('/preview/<token>')
def preview_post(token):
    """Display a post preview using share token."""
    if not token or len(token) < 10:
        abort(404)
    
    db = get_db()
    
    post = db.execute('SELECT * FROM posts WHERE share_token = ?', (token,)).fetchone()
    if not post:
        abort(404)
    
    # Get author info
    author = None
    if post['author']:
        author = db.execute('SELECT * FROM authors WHERE name = ?', (post['author'],)).fetchone()
    
    # Get settings
    template_css = get_setting('template_css', 'default.css')
    blog_title = get_setting(f'blog_title_{post["language"]}', get_setting('blog_title', 'My Blog'))
    blog_subtitle = get_setting(f'blog_subtitle_{post["language"]}', get_setting('blog_subtitle_en', ''))
    
    # Get meta image
    meta_image = None
    if post['featured_image']:
        meta_image = request.url_root + f"static/uploads/{post['featured_image']}"
    
    g.language = post['language']
    
    return render_template('post_preview.html',
                         post=post,
                         author=author,
                         lang=post['language'],
                         meta_description=post['excerpt'] or (post['content'][:160] if post['content'] else ''),
                         meta_image=meta_image,
                         blog_title=blog_title,
                         blog_subtitle=blog_subtitle,
                         template_css=template_css,
                         languages=LANGUAGES,
                         is_preview=True)


@app.route('/preview/page/<token>')
def preview_page(token):
    """Display a page preview using share token."""
    if not token or len(token) < 10:
        abort(404)

    db = get_db()

    page = db.execute('SELECT * FROM pages WHERE share_token = ?', (token,)).fetchone()
    if not page:
        abort(404)

    template_css = get_setting('template_css', 'default.css')
    blog_title = get_setting(f'blog_title_{page["language"]}', get_setting('blog_title', 'My Blog'))
    blog_subtitle = get_setting(f'blog_subtitle_{page["language"]}', get_setting('blog_subtitle_en', ''))

    g.language = page['language']
    page = dict(page)
    page['reading_time'] = calculate_reading_time(page['content'])

    return render_template('page_preview.html',
                         page=page,
                         lang=page['language'],
                         meta_description=(page['content'][:160] if page['content'] else ''),
                         blog_title=blog_title,
                         blog_subtitle=blog_subtitle,
                         template_css=template_css,
                         languages=LANGUAGES,
                         is_preview=True)
