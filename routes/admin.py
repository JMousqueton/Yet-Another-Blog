"""Admin panel and admin JSON APIs."""
import json
import os
from PIL import Image
from database import derived_tables, rebuild_fts
from datetime import datetime
from flask import abort, flash, jsonify, make_response, redirect, render_template, request, session, url_for
from werkzeug.utils import secure_filename
from core import (
    LANGUAGES,
    TRANSLATIONS,
    _prepare_image,
    _safe_open_image,
    _safe_redirect,
    _save_webp,
    admin_required,
    app,
    calculate_reading_time,
    get_dashboard_summary,
    get_db,
    get_most_viewed_posts,
    get_post_view_count,
    get_reading_patterns,
    get_setting,
    get_top_helpful_posts,
    get_top_not_helpful_posts,
    get_traffic_sources,
    limiter,
    login_required,
    normalize_slug,
    save_author_image,
    set_setting,
)


def _quote_sqlite_identifier(name):
    """Safely quote a SQLite identifier (table/column name)."""
    return '"' + str(name).replace('"', '""') + '"'


# Bulk approve/delete for comments
@app.route('/admin/comments/bulk-action', methods=['POST'])
@login_required
@admin_required
def admin_bulk_comment_action():
    action = request.form.get('action')
    comment_ids = request.form.getlist('comment_ids')
    if not comment_ids:
        flash('No comments selected.', 'warning')
        return _safe_redirect(request.referrer, url_for('admin_comments'))
    db = get_db()
    placeholders = ','.join(['?'] * len(comment_ids))
    if action == 'approve':
        db.execute(f"UPDATE comments SET status = 'approved' WHERE id IN ({placeholders})", comment_ids)
        db.commit()
        flash(f"Approved {len(comment_ids)} comment(s).", 'success')
    elif action == 'delete':
        db.execute(f"DELETE FROM comments WHERE id IN ({placeholders})", comment_ids)
        db.commit()
        flash(f"Deleted {len(comment_ids)} comment(s).", 'success')
    else:
        flash('Invalid action.', 'danger')
    return _safe_redirect(request.referrer, url_for('admin_comments'))


@app.route('/admin')
@app.route('/admin/dashboard')
@login_required
def admin_dashboard():
    """Dashboard (always shows full blog stats)."""
    db = get_db()

    total_posts = db.execute('SELECT COUNT(*) as count FROM posts').fetchone()['count']
    published_posts = db.execute("SELECT COUNT(*) as count FROM posts WHERE status = 'published'").fetchone()['count']
    draft_posts = db.execute("SELECT COUNT(*) as count FROM posts WHERE status = 'draft'").fetchone()['count']
    scheduled_posts = db.execute("SELECT COUNT(*) as count FROM posts WHERE status = 'scheduled'").fetchone()['count']
    recent_posts = db.execute("SELECT * FROM posts ORDER BY created_at DESC LIMIT 10").fetchall()

    # Get future scheduled posts (publish_date > now)
    future_scheduled = db.execute(
        "SELECT title, slug, language, author, publish_date FROM posts WHERE status = 'scheduled' AND datetime(publish_date) > datetime('now') ORDER BY publish_date ASC"
    ).fetchall()

    # Print future scheduled posts to the console
    if future_scheduled:
        print("\n📅 Future scheduled posts:")
        for post in future_scheduled:
            print(f"  - {post['title']} (by {post['author']}, {post['publish_date']})")
        print()

    posts_with_reading_time = []
    for post in recent_posts:
        post_dict = dict(post)
        post_dict['reading_time'] = calculate_reading_time(post_dict['content'])
        post_dict['view_count'] = get_post_view_count(post_dict['id'])
        posts_with_reading_time.append(post_dict)

    return render_template('admin/dashboard.html',
                         total_posts=total_posts,
                         published_posts=published_posts,
                         draft_posts=draft_posts,
                         scheduled_posts=scheduled_posts,
                         recent_posts=posts_with_reading_time,
                         future_scheduled=future_scheduled,
                         is_admin_user=session.get('is_admin'))


@app.route('/admin/posts')
@login_required
def admin_posts():
    """Admin posts list page."""
    db = get_db()
    is_admin_user = bool(session.get('is_admin'))
    current_author = session.get('user_name')
    
    # Get filter parameters
    status_filter = request.args.get('status', 'all')
    language_filter = request.args.get('language', 'all')
    search_query = request.args.get('q', '').strip()
    
    # Build query
    query = 'SELECT * FROM posts WHERE 1=1'
    params = []
    
    if not is_admin_user:
        query += ' AND author = ?'
        params.append(current_author)
    
    if status_filter != 'all':
        query += ' AND status = ?'
        params.append(status_filter)
    
    if language_filter != 'all':
        query += ' AND language = ?'
        params.append(language_filter)
    
    if search_query:
        query += ' AND (title LIKE ? OR content LIKE ?)'
        params.extend([f'%{search_query}%', f'%{search_query}%'])
    
    query += ' ORDER BY created_at DESC'
    
    posts = db.execute(query, params).fetchall()
    
    # Add reading time and view count to posts
    posts_with_reading_time = []
    for post in posts:
        post_dict = dict(post)
        post_dict['reading_time'] = calculate_reading_time(post_dict['content'])
        post_dict['view_count'] = get_post_view_count(post_dict['id'])
        posts_with_reading_time.append(post_dict)

    return render_template('admin/posts.html',
                         posts=posts_with_reading_time,
                         status_filter=status_filter,
                         language_filter=language_filter,
                         search_query=search_query,
                         languages=LANGUAGES,
                         is_admin_user=is_admin_user)


@app.route('/admin/pages')
@login_required
def admin_pages():
    """Admin pages list page."""
    db = get_db()
    is_admin_user = bool(session.get('is_admin'))
    current_author = session.get('user_name')

    status_filter = request.args.get('status', 'all')
    language_filter = request.args.get('language', 'all')
    search_query = request.args.get('q', '').strip()

    query = 'SELECT * FROM pages WHERE 1=1'
    params = []

    if not is_admin_user:
        query += ' AND author = ?'
        params.append(current_author)

    if status_filter != 'all':
        query += ' AND status = ?'
        params.append(status_filter)

    if language_filter != 'all':
        query += ' AND language = ?'
        params.append(language_filter)

    if search_query:
        query += ' AND (title LIKE ? OR content LIKE ?)'
        params.extend([f'%{search_query}%', f'%{search_query}%'])

    query += ' ORDER BY created_at DESC'

    pages = db.execute(query, params).fetchall()

    pages_with_reading_time = []
    for page in pages:
        page_dict = dict(page)
        page_dict['reading_time'] = calculate_reading_time(page_dict['content'])
        pages_with_reading_time.append(page_dict)

    return render_template('admin/pages.html',
                         pages=pages_with_reading_time,
                         status_filter=status_filter,
                         language_filter=language_filter,
                         search_query=search_query,
                         languages=LANGUAGES,
                         is_admin_user=is_admin_user)


@app.route('/admin/contact-messages')
@login_required
@admin_required
def admin_contact_messages():
    """Inbox listing for contact form submissions."""
    db = get_db()
    language_filter = request.args.get('language', 'all')
    status_filter = request.args.get('status', 'all')

    query = 'SELECT * FROM contact_messages WHERE 1=1'
    params = []

    if language_filter != 'all':
        query += ' AND language = ?'
        params.append(language_filter)

    if status_filter == 'unread':
        query += ' AND is_read = 0'
    elif status_filter == 'read':
        query += ' AND is_read = 1'

    query += ' ORDER BY created_at DESC'

    messages = db.execute(query, params).fetchall()

    return render_template('admin/contact_messages.html',
                         messages=messages,
                         languages=LANGUAGES,
                         language_filter=language_filter,
                         status_filter=status_filter)


@app.route('/admin/contact-messages/<int:message_id>')
@login_required
@admin_required
def admin_view_contact_message(message_id):
    """View a single contact message and mark it read."""
    db = get_db()
    message = db.execute('SELECT * FROM contact_messages WHERE id = ?', (message_id,)).fetchone()
    if not message:
        flash('Message not found', 'error')
        return redirect(url_for('admin_contact_messages'))

    if not message['is_read']:
        db.execute('UPDATE contact_messages SET is_read = 1 WHERE id = ?', (message_id,))
        db.commit()

    return render_template('admin/contact_message_detail.html', message=message)


@app.route('/admin/contact-messages/<int:message_id>/mark-unread', methods=['POST'])
@login_required
@admin_required
def admin_mark_contact_unread(message_id):
    db = get_db()
    db.execute('UPDATE contact_messages SET is_read = 0 WHERE id = ?', (message_id,))
    db.commit()
    flash('Message marked as unread', 'success')
    ref = request.referrer or ''
    if '/admin/contact-messages' in ref:
        return _safe_redirect(ref, url_for('admin_contact_messages'))
    return redirect(url_for('admin_contact_messages'))


@app.route('/admin/contact-messages/<int:message_id>/delete', methods=['POST'])
@login_required
@admin_required
def admin_delete_contact_message(message_id):
    db = get_db()
    message = db.execute('SELECT id FROM contact_messages WHERE id = ?', (message_id,)).fetchone()
    if not message:
        flash('Message not found', 'error')
        return redirect(url_for('admin_contact_messages'))
    db.execute('DELETE FROM contact_messages WHERE id = ?', (message_id,))
    db.commit()
    flash('Message deleted', 'success')
    return redirect(url_for('admin_contact_messages'))


@app.route('/admin/comments')
@login_required
@admin_required
def admin_comments():
    """Moderate public comments."""
    status = request.args.get('status', 'pending')
    db = get_db()

    query = '''
        SELECT c.*, p.title as post_title, p.slug as post_slug, p.language as post_language, p.author as post_author
        FROM comments c
        JOIN posts p ON c.post_id = p.id
    '''
    params = []

    if status != 'all':
        query += ' WHERE c.status = ?'
        params.append(status)

    query += ' ORDER BY c.created_at DESC LIMIT 200'

    comments = db.execute(query, params).fetchall()

    # Get translation for 'author' tag in the current language (fallback to English)
    lang = comments[0]['post_language'] if comments else 'en'
    author_tag = TRANSLATIONS.get(lang, TRANSLATIONS['en']).get('author', {}).get('author', 'author')
    return render_template('admin/comments.html', comments=comments, status=status, author_tag=author_tag)


@app.route('/admin/comments/<int:comment_id>/approve', methods=['POST'])
@login_required
@admin_required
def admin_approve_comment(comment_id):
    db = get_db()
    # Only approve if the comment is still pending
    updated = db.execute("UPDATE comments SET status = 'approved' WHERE id = ? AND status = 'pending'", (comment_id,)).rowcount
    db.commit()
    if updated:
        flash('Comment approved and published', 'success')
    else:
        # If not updated, check if it exists and is already approved
        row = db.execute("SELECT status FROM comments WHERE id = ?", (comment_id,)).fetchone()
        if row and row['status'] == 'approved':
            flash('Comment is already approved.', 'info')
        else:
            flash('Comment not found', 'error')

    return _safe_redirect(request.referrer, url_for('admin_comments'))


@app.route('/admin/comments/<int:comment_id>/delete', methods=['POST'])
@login_required
@admin_required
def admin_delete_comment(comment_id):
    db = get_db()
    deleted = db.execute('DELETE FROM comments WHERE id = ?', (comment_id,)).rowcount
    db.commit()
    if deleted:
        flash('Comment deleted', 'success')
    else:
        flash('Comment not found', 'error')
    return _safe_redirect(request.referrer, url_for('admin_comments'))


@app.route('/admin/posts/delete/<int:post_id>', methods=['POST'])
@login_required
def admin_delete_post(post_id):
    """Delete a post."""
    db = get_db()
    
    post = db.execute('SELECT * FROM posts WHERE id = ?', (post_id,)).fetchone()
    if not post:
        flash('Post not found', 'error')
        return redirect(url_for('admin_posts'))
    is_admin_user = bool(session.get('is_admin'))
    current_author = session.get('user_name')
    if not is_admin_user and post['author'] != current_author:
        abort(403)
    
    db.execute('DELETE FROM posts WHERE id = ?', (post_id,))
    db.commit()
    flash(f'Post "{post["title"]}" deleted successfully!', 'success')
    
    return redirect(url_for('admin_posts'))


@app.route('/admin/pages/delete/<int:page_id>', methods=['POST'])
@login_required
def admin_delete_page(page_id):
    """Delete a page."""
    db = get_db()

    page = db.execute('SELECT * FROM pages WHERE id = ?', (page_id,)).fetchone()
    if not page:
        flash('Page not found', 'error')
        return redirect(url_for('admin_pages'))

    is_admin_user = bool(session.get('is_admin'))
    current_author = session.get('user_name')
    if not is_admin_user and page['author'] != current_author:
        abort(403)

    db.execute('DELETE FROM pages WHERE id = ?', (page_id,))
    db.commit()
    flash(f'Page "{page["title"]}" deleted successfully!', 'success')

    return redirect(url_for('admin_pages'))


@app.route('/admin/posts/<int:post_id>/generate-share-link', methods=['POST'])
@login_required
def admin_generate_share_link(post_id):
    """Generate a shareable preview link for a draft post."""
    db = get_db()
    
    post = db.execute('SELECT * FROM posts WHERE id = ?', (post_id,)).fetchone()
    if not post:
        return jsonify({'success': False, 'error': 'Post not found'}), 404
    
    # Check permissions
    is_admin_user = bool(session.get('is_admin'))
    current_author = session.get('user_name')
    if not is_admin_user and post['author'] != current_author:
        return jsonify({'success': False, 'error': 'Unauthorized'}), 403
    
    # Generate unique token
    import secrets
    share_token = secrets.token_urlsafe(32)
    
    # Update post with share token
    db.execute('UPDATE posts SET share_token = ? WHERE id = ?', (share_token, post_id))
    db.commit()
    
    # Return the preview URL - use absolute URL
    preview_url = request.url_root.rstrip('/') + f'/preview/{share_token}'
    return jsonify({'success': True, 'preview_url': preview_url})


@app.route('/admin/pages/<int:page_id>/generate-share-link', methods=['POST'])
@login_required
def admin_generate_page_share_link(page_id):
    """Generate a shareable preview link for a draft page."""
    db = get_db()

    page = db.execute('SELECT * FROM pages WHERE id = ?', (page_id,)).fetchone()
    if not page:
        return jsonify({'success': False, 'error': 'Page not found'}), 404

    is_admin_user = bool(session.get('is_admin'))
    current_author = session.get('user_name')
    if not is_admin_user and page['author'] != current_author:
        return jsonify({'success': False, 'error': 'Unauthorized'}), 403

    import secrets
    share_token = secrets.token_urlsafe(32)

    db.execute('UPDATE pages SET share_token = ? WHERE id = ?', (share_token, page_id))
    db.commit()

    preview_url = request.url_root.rstrip('/') + f'/preview/page/{share_token}'
    return jsonify({'success': True, 'preview_url': preview_url})


@app.route('/admin/posts/<int:post_id>/publish-now', methods=['POST'])
@login_required
def admin_publish_now(post_id):
    """Publish a draft post immediately."""
    db = get_db()
    
    post = db.execute('SELECT * FROM posts WHERE id = ?', (post_id,)).fetchone()
    if not post:
        return jsonify({'success': False, 'error': 'Post not found'}), 404
    
    # Check permissions
    is_admin_user = bool(session.get('is_admin'))
    current_author = session.get('user_name')
    if not is_admin_user and post['author'] != current_author:
        return jsonify({'success': False, 'error': 'Unauthorized'}), 403
    
    # Update post status to published with current date/time
    current_datetime = datetime.now().isoformat()
    db.execute('UPDATE posts SET status = ?, publish_date = ? WHERE id = ?',
               ('published', current_datetime, post_id))
    db.commit()
    
    return jsonify({'success': True, 'message': 'Post published successfully'})


@app.route('/admin/pages/<int:page_id>/publish-now', methods=['POST'])
@login_required
def admin_publish_page_now(page_id):
    """Publish a draft page immediately."""
    db = get_db()

    page = db.execute('SELECT * FROM pages WHERE id = ?', (page_id,)).fetchone()
    if not page:
        return jsonify({'success': False, 'error': 'Page not found'}), 404

    is_admin_user = bool(session.get('is_admin'))
    current_author = session.get('user_name')
    if not is_admin_user and page['author'] != current_author:
        return jsonify({'success': False, 'error': 'Unauthorized'}), 403

    current_datetime = datetime.now().isoformat()
    db.execute('UPDATE pages SET status = ?, publish_date = ? WHERE id = ?',
               ('published', current_datetime, page_id))
    db.commit()

    return jsonify({'success': True, 'message': 'Page published successfully'})


@app.route('/admin/posts/new', methods=['GET', 'POST'])
@login_required
def admin_new_post():
    """Create a new post."""
    db = get_db()
    is_admin_user = bool(session.get('is_admin'))
    current_author = session.get('user_name')
    comments_global_on = get_setting('enable_comments', 'off') == 'on'
    
    # Get authors list (restricted for non-admins)
    if is_admin_user:
        authors = db.execute('SELECT name FROM authors ORDER BY name').fetchall()
        authors_list = [dict(a)['name'] for a in authors]
    else:
        authors_list = [current_author] if current_author else []
    
    if request.method == 'POST':
        title = request.form.get('title')
        slug = normalize_slug(request.form.get('slug') or title)
        content = request.form.get('content')
        excerpt = request.form.get('excerpt')
        language = request.form.get('language')
        status = request.form.get('status')
        publish_date = request.form.get('publish_date')
        author = request.form.get('author') if is_admin_user else current_author
        enable_comments = 1 if request.form.get('enable_comments') else 0
        
        # Validation
        if not all([title, slug, content, language, status, publish_date, author]):
            flash('Please fill in all required fields', 'error')
            return render_template('admin/new_post.html', 
                                 languages=LANGUAGES,
                                 authors=authors_list,
                                 current_user=session.get('user_name'),
                                 form_data=request.form,
                                 form_enable_comments=enable_comments,
                                 global_comments_on=comments_global_on)
        
        # Check if slug already exists for this language
        existing = db.execute('''
            SELECT * FROM posts WHERE slug = ? AND language = ?
        ''', (slug, language)).fetchone()

        # Block silently overwriting another author's post via slug collision.
        if existing and not is_admin_user and existing['author'] != current_author:
            flash('This slug is already taken. Please choose another.', 'error')
            return render_template('admin/new_post.html',
                                 languages=LANGUAGES,
                                 authors=authors_list,
                                 current_user=session.get('user_name'),
                                 form_data=request.form,
                                 form_enable_comments=enable_comments,
                                 global_comments_on=comments_global_on)

        if existing:
            # If the post already exists (e.g., a draft), update it with new data instead of creating a duplicate
            try:
                featured_image = existing['featured_image']
                if 'featured_image' in request.files:
                    file = request.files['featured_image']
                    if file and file.filename:
                        base = os.path.splitext(secure_filename(f"post_{datetime.now().timestamp()}_{file.filename}"))[0]
                        filename = base + '.webp'
                        filepath = os.path.join('static', 'uploads', filename)
                        os.makedirs(os.path.join('static', 'uploads'), exist_ok=True)
                        try:
                            img = _prepare_image(_safe_open_image(file.stream), max_width=1200)
                            _save_webp(img, filepath)
                            featured_image = filename
                        except Exception as e:
                            flash(f'Error processing image: {str(e)}', 'warning')
                featured = 1 if request.form.get('featured') else 0
                db.execute('''
                    UPDATE posts SET 
                        title = ?, slug = ?, content = ?, excerpt = ?, language = ?, status = ?, publish_date = ?, author = ?, featured_image = ?, featured = ?, enable_comments = ?, updated_at = ?
                    WHERE id = ?
                ''', (title, slug, content, excerpt, language, status, publish_date, author, featured_image, featured, enable_comments, datetime.now().isoformat(), existing['id']))
                db.commit()
                flash(f'Post "{title}" updated successfully!', 'success')
                return redirect(url_for('admin_edit_post', post_id=existing['id']))
            except Exception as e:
                flash(f'Error updating post: {str(e)}', 'error')
                return render_template('admin/new_post.html', 
                                     languages=LANGUAGES,
                                     authors=authors_list,
                                     current_user=session.get('user_name'),
                                     form_data=request.form,
                                     form_enable_comments=enable_comments,
                                     global_comments_on=comments_global_on)
        
        # Insert post
        try:
            # Handle featured image upload
            featured_image = None
            if 'featured_image' in request.files:
                file = request.files['featured_image']
                if file and file.filename:
                    base = os.path.splitext(secure_filename(f"post_{datetime.now().timestamp()}_{file.filename}"))[0]
                    filename = base + '.webp'
                    filepath = os.path.join('static', 'uploads', filename)
                    os.makedirs(os.path.join('static', 'uploads'), exist_ok=True)
                    try:
                        img = _prepare_image(_safe_open_image(file.stream), max_width=1200)
                        _save_webp(img, filepath)
                        featured_image = filename
                    except Exception as e:
                        flash(f'Error processing image: {str(e)}', 'warning')

            # Handle featured checkbox
            featured = 1 if request.form.get('featured') else 0

            db.execute('''
                INSERT INTO posts (title, slug, content, excerpt, language, status, publish_date, author, featured_image, featured, enable_comments, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (title, slug, content, excerpt, language, status, publish_date, author, featured_image, featured, enable_comments,
                  datetime.now().isoformat(), datetime.now().isoformat()))
            db.commit()
            
            flash(f'Post "{title}" created successfully!', 'success')
            return redirect(url_for('admin_posts'))
        except Exception as e:
            flash(f'Error creating post: {str(e)}', 'error')
            return render_template('admin/new_post.html', 
                                 languages=LANGUAGES,
                                 authors=authors_list,
                                 current_user=session.get('user_name'),
                                 form_data=request.form,
                                 form_enable_comments=enable_comments,
                                 global_comments_on=comments_global_on)
    
    # GET request
    form_enable_comments = 1 if comments_global_on else 0
    return render_template('admin/new_post.html', 
                         languages=LANGUAGES,
                         authors=authors_list,
                         current_user=session.get('user_name'),
                         form_data={},
                         form_enable_comments=form_enable_comments,
                         global_comments_on=comments_global_on)


@app.route('/admin/pages/new', methods=['GET', 'POST'])
@login_required
def admin_new_page():
    """Create a new page."""
    db = get_db()
    is_admin_user = bool(session.get('is_admin'))
    current_author = session.get('user_name')

    if is_admin_user:
        authors = db.execute('SELECT name FROM authors ORDER BY name').fetchall()
        authors_list = [dict(a)['name'] for a in authors]
    else:
        authors_list = [current_author] if current_author else []

    if request.method == 'POST':
        title = request.form.get('title')
        slug = normalize_slug(request.form.get('slug') or title)
        content = request.form.get('content')
        language = request.form.get('language')
        status = request.form.get('status')
        publish_date = request.form.get('publish_date')
        author = request.form.get('author') if is_admin_user else current_author

        if not all([title, slug, content, language, status, publish_date, author]):
            flash('Please fill in all required fields', 'error')
            return render_template('admin/new_page.html',
                                 languages=LANGUAGES,
                                 authors=authors_list,
                                 current_user=session.get('user_name'),
                                 form_data=request.form)

        existing = db.execute('SELECT * FROM pages WHERE slug = ? AND language = ?', (slug, language)).fetchone()
        if existing:
            flash(f'A page with slug "{slug}" already exists in {language.upper()}', 'error')
            return render_template('admin/new_page.html',
                                 languages=LANGUAGES,
                                 authors=authors_list,
                                 current_user=session.get('user_name'),
                                 form_data=request.form)

        try:
            db.execute('''
                INSERT INTO pages (title, slug, content, language, status, publish_date, author, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (title, slug, content, language, status, publish_date, author,
                  datetime.now().isoformat(), datetime.now().isoformat()))
            db.commit()

            flash(f'Page "{title}" created successfully!', 'success')
            return redirect(url_for('admin_pages'))
        except Exception as e:
            flash(f'Error creating page: {str(e)}', 'error')
            return render_template('admin/new_page.html',
                                 languages=LANGUAGES,
                                 authors=authors_list,
                                 current_user=session.get('user_name'),
                                 form_data=request.form)

    return render_template('admin/new_page.html',
                         languages=LANGUAGES,
                         authors=authors_list,
                         current_user=session.get('user_name'),
                         form_data={})


@app.route('/admin/posts/edit/<int:post_id>', methods=['GET', 'POST'])
@login_required
def admin_edit_post(post_id):
    """Edit an existing post."""
    db = get_db()
    post = db.execute('SELECT * FROM posts WHERE id = ?', (post_id,)).fetchone()
    
    if not post:
        flash('Post not found', 'error')
        return redirect(url_for('admin_posts'))
    else:
        post = dict(post)
    
    is_admin_user = bool(session.get('is_admin'))
    current_author = session.get('user_name')
    
    # Only admins or the post author can edit
    if not is_admin_user and post['author'] != current_author:
        abort(403)
    
    # Get authors list
    if is_admin_user:
        authors = db.execute('SELECT name FROM authors ORDER BY name').fetchall()
        authors_list = [dict(a)['name'] for a in authors]
    else:
        authors_list = [current_author] if current_author else []
    
    if request.method == 'POST':
        title = request.form.get('title')
        slug = normalize_slug(request.form.get('slug') or title)
        content = request.form.get('content')
        excerpt = request.form.get('excerpt')
        language = request.form.get('language')
        status = request.form.get('status')
        publish_date = request.form.get('publish_date')
        author = request.form.get('author') if is_admin_user else current_author
        enable_comments = 1 if request.form.get('enable_comments') else 0
        
        # Validation
        if not all([title, slug, content, language, status, publish_date, author]):
            flash('Please fill in all required fields', 'error')
            return render_template('admin/edit_post.html', 
                                 languages=LANGUAGES,
                                 authors=authors_list,
                                 current_user=session.get('user_name'),
                                 post=post,
                                 form_data=request.form,
                                 form_enable_comments=enable_comments)
        
        # Check if slug already exists for this language (excluding current post)
        existing = db.execute('''
            SELECT id FROM posts WHERE slug = ? AND language = ? AND id != ?
        ''', (slug, language, post_id)).fetchone()
        
        if existing:
            flash(f'A post with slug "{slug}" already exists in {language.upper()}', 'error')
            return render_template('admin/edit_post.html', 
                                 languages=LANGUAGES,
                                 authors=authors_list,
                                 current_user=session.get('user_name'),
                                 post=post,
                                 form_data=request.form,
                                 form_enable_comments=enable_comments)
        
        # Update post
        try:
            # Handle featured image upload
            featured_image = dict(post)['featured_image']  # Keep existing image by default
            if 'featured_image' in request.files:
                file = request.files['featured_image']
                if file and file.filename:
                    base = os.path.splitext(secure_filename(f"post_{datetime.now().timestamp()}_{file.filename}"))[0]
                    filename = base + '.webp'
                    filepath = os.path.join('static', 'uploads', filename)
                    os.makedirs(os.path.join('static', 'uploads'), exist_ok=True)
                    try:
                        img = _prepare_image(_safe_open_image(file.stream), max_width=1200)
                        _save_webp(img, filepath)
                        featured_image = filename
                    except Exception as e:
                        flash(f'Error processing image: {str(e)}', 'warning')

            # Handle featured checkbox
            featured = 1 if request.form.get('featured') else 0

            db.execute('''
                UPDATE posts SET
                    title = ?, slug = ?, content = ?, excerpt = ?, 
                    language = ?, status = ?, publish_date = ?, author = ?, 
                    featured_image = ?, featured = ?, enable_comments = ?, updated_at = ?
                WHERE id = ?
            ''', (title, slug, content, excerpt, language, status, publish_date, author, 
                  featured_image, featured, enable_comments, datetime.now().isoformat(), post_id))
            db.commit()
            
            flash(f'Post "{title}" updated successfully!', 'success')
            return redirect(url_for('admin_posts'))
        except Exception as e:
            flash(f'Error updating post: {str(e)}', 'error')
            return render_template('admin/edit_post.html', 
                                 languages=LANGUAGES,
                                 authors=authors_list,
                                 current_user=session.get('user_name'),
                                 post=post,
                                 form_data=request.form,
                                 form_enable_comments=enable_comments)
    
    # GET request - populate form with post data
    return render_template('admin/edit_post.html', 
                         languages=LANGUAGES,
                         authors=authors_list,
                         current_user=session.get('user_name'),
                         post=post,
                         form_data=post,
                         form_enable_comments=post.get('enable_comments', 0))


@app.route('/admin/pages/edit/<int:page_id>', methods=['GET', 'POST'])
@login_required
def admin_edit_page(page_id):
    """Edit an existing page."""
    db = get_db()
    page = db.execute('SELECT * FROM pages WHERE id = ?', (page_id,)).fetchone()

    if not page:
        flash('Page not found', 'error')
        return redirect(url_for('admin_pages'))

    is_admin_user = bool(session.get('is_admin'))
    current_author = session.get('user_name')

    if not is_admin_user and page['author'] != current_author:
        abort(403)

    if is_admin_user:
        authors = db.execute('SELECT name FROM authors ORDER BY name').fetchall()
        authors_list = [dict(a)['name'] for a in authors]
    else:
        authors_list = [current_author] if current_author else []

    if request.method == 'POST':
        title = request.form.get('title')
        slug = normalize_slug(request.form.get('slug') or title)
        content = request.form.get('content')
        language = request.form.get('language')
        status = request.form.get('status')
        publish_date = request.form.get('publish_date')
        author = request.form.get('author') if is_admin_user else current_author

        if not all([title, slug, content, language, status, publish_date, author]):
            flash('Please fill in all required fields', 'error')
            return render_template('admin/edit_page.html',
                                 languages=LANGUAGES,
                                 authors=authors_list,
                                 current_user=session.get('user_name'),
                                 page=page,
                                 form_data=request.form)

        existing = db.execute('SELECT id FROM pages WHERE slug = ? AND language = ? AND id != ?', (slug, language, page_id)).fetchone()
        if existing:
            flash(f'A page with slug "{slug}" already exists in {language.upper()}', 'error')
            return render_template('admin/edit_page.html',
                                 languages=LANGUAGES,
                                 authors=authors_list,
                                 current_user=session.get('user_name'),
                                 page=page,
                                 form_data=request.form)

        try:
            db.execute('''
                UPDATE pages SET 
                    title = ?, slug = ?, content = ?, 
                    language = ?, status = ?, publish_date = ?, author = ?, 
                    updated_at = ?
                WHERE id = ?
            ''', (title, slug, content, language, status, publish_date, author,
                  datetime.now().isoformat(), page_id))
            db.commit()

            flash(f'Page "{title}" updated successfully!', 'success')
            return redirect(url_for('admin_pages'))
        except Exception as e:
            flash(f'Error updating page: {str(e)}', 'error')
            return render_template('admin/edit_page.html',
                                 languages=LANGUAGES,
                                 authors=authors_list,
                                 current_user=session.get('user_name'),
                                 page=page,
                                 form_data=request.form)

    return render_template('admin/edit_page.html',
                         languages=LANGUAGES,
                         authors=authors_list,
                         current_user=session.get('user_name'),
                         page=page,
                         form_data=page)


@app.route('/admin/media', methods=['GET', 'POST'])
@login_required
@admin_required
def admin_media():
    """Manage media files."""
    uploads_dir = os.path.join('static', 'uploads')
    os.makedirs(uploads_dir, exist_ok=True)
    
    if request.method == 'POST':
        # Handle file upload
        if 'media_file' in request.files:
            file = request.files['media_file']
            if file and file.filename:
                ext = file.filename.rsplit('.', 1)[1].lower()
                try:
                    filename = secure_filename(f"media_{datetime.now().timestamp()}_{file.filename}")
                    filepath = os.path.join(uploads_dir, filename)
                    if ext in {'jpg', 'jpeg', 'png', 'gif', 'webp'}:
                        # Save and optimize image
                        img = _safe_open_image(file.stream)
                        if img.mode == 'RGBA':
                            img = img.convert('RGB')
                        max_width = 1200
                        if img.width > max_width:
                            ratio = max_width / img.width
                            new_height = int(img.height * ratio)
                            img = img.resize((max_width, new_height), Image.Resampling.LANCZOS)
                        img.save(filepath, 'JPEG', quality=85, optimize=True)
                        flash('Image uploaded successfully!', 'success')
                    elif ext == 'pdf':
                        # Verify PDF magic bytes before trusting the .pdf extension.
                        head = file.stream.read(5)
                        file.stream.seek(0)
                        if head != b'%PDF-':
                            flash('Invalid PDF file.', 'error')
                            return redirect(url_for('admin_media'))
                        file.save(filepath)
                        # Extract PDF metadata (PyPDF2 is deprecated; use the maintained pypdf fork).
                        try:
                            try:
                                from pypdf import PdfReader
                            except ImportError:
                                from PyPDF2 import PdfReader
                            reader = PdfReader(filepath)
                            info = reader.metadata or {}
                            num_pages = len(reader.pages)
                            meta = {
                                'title': info.title if info.title else '',
                                'author': info.author if info.author else '',
                                'subject': info.subject if info.subject else '',
                                'creator': info.creator if info.creator else '',
                                'producer': info.producer if info.producer else '',
                                'num_pages': num_pages
                            }
                            import json
                            with open(filepath + '.meta.json', 'w') as metafile:
                                json.dump(meta, metafile)
                            flash('PDF uploaded successfully!', 'success')
                        except Exception as meta_e:
                            error_msg = f"Error extracting PDF metadata: {meta_e}"
                            print(error_msg)
                            flash(error_msg, 'error')
                    else:
                        flash('Unsupported file type.', 'error')
                except Exception as e:
                    flash(f'Error uploading file: {str(e)}', 'error')
            return redirect(url_for('admin_media'))
    
    # Get all media files
    media_files = []
    try:
        if os.path.exists(uploads_dir):
            import json
            allowed_exts = ('.jpg', '.jpeg', '.png', '.gif', '.webp', '.pdf')
            for filename in os.listdir(uploads_dir):
                if not filename.lower().endswith(allowed_exts):
                    continue
                filepath = os.path.join(uploads_dir, filename)
                file_size = os.path.getsize(filepath)
                file_size_kb = round(file_size / 1024, 2)
                file_mtime = os.path.getmtime(filepath)
                file_date = datetime.fromtimestamp(file_mtime).strftime('%Y-%m-%d %H:%M:%S')
                media = {
                    'filename': filename,
                    'url': url_for('static', filename=f'uploads/{filename}'),
                    'size': file_size_kb,
                    'date': file_date
                }
                if filename.lower().endswith(('.jpg', '.jpeg', '.png', '.gif', '.webp')):
                    try:
                        with _safe_open_image(filepath) as img:
                            media['resolution'] = f"{img.width}x{img.height}"
                    except Exception as img_e:
                        print(f"Error reading image resolution: {img_e}")
                if filename.lower().endswith('.pdf'):
                    meta_path = filepath + '.meta.json'
                    if os.path.exists(meta_path):
                        try:
                            with open(meta_path, 'r') as metafile:
                                meta = json.load(metafile)
                            media['pdf_meta'] = meta
                        except Exception as meta_e:
                            print(f"Error reading PDF metadata: {meta_e}")
                media_files.append(media)
            # Sort by date (newest first)
            media_files.sort(key=lambda x: x['filename'], reverse=True)
    except Exception as e:
        flash(f'Error reading media files: {str(e)}', 'error')
    
    return render_template('admin/media.html', media_files=media_files)


@app.route('/admin/media/delete/<filename>', methods=['POST'])
@login_required
@admin_required
def admin_delete_media(filename):
    """Delete a media file."""
    try:
        uploads_root = os.path.realpath(os.path.join('static', 'uploads'))
        safe_name = secure_filename(filename)

        if not safe_name:
            flash('Invalid filename', 'error')
            return redirect(url_for('admin_media'))

        filepath = os.path.realpath(os.path.join(uploads_root, safe_name))

        # Verify resolved path is strictly within uploads directory
        if not filepath.startswith(uploads_root + os.sep):
            flash('Invalid file path', 'error')
            return redirect(url_for('admin_media'))

        if os.path.exists(filepath) and os.path.isfile(filepath):
            return redirect(url_for('admin_media'))

        filepath = os.path.realpath(os.path.join(uploads_root, safe_name))

        # Ensure the resolved path is strictly within uploads_root
        if os.path.commonpath([uploads_root, filepath]) != uploads_root:

            return redirect(url_for('admin_media'))

        if os.path.exists(filepath):
            os.remove(filepath)
            flash('Image deleted successfully!', 'success')
        else:
            flash('File not found', 'error')
    except Exception as e:
        flash(f'Error deleting image: {str(e)}', 'error')

    return redirect(url_for('admin_media'))


@app.route('/admin/authors', methods=['GET'])
@login_required
def admin_authors():
    """List authors (admins see all, authors see only themselves)."""
    db = get_db()
    if session.get('is_admin'):
        authors = db.execute('SELECT * FROM authors ORDER BY name').fetchall()
    else:
        authors = db.execute('SELECT * FROM authors WHERE id = ?', (session.get('user_id'),)).fetchall()
    return render_template('admin/authors.html', authors=authors, is_admin_user=session.get('is_admin'))


@app.route('/admin/authors/new', methods=['GET', 'POST'])
@login_required
@admin_required
def admin_new_author():
    """Create a new author."""
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        email = request.form.get('email', '').strip()
        password = request.form.get('password', '').strip()
        bio_en = request.form.get('bio_en', '').strip()
        bio_fr = request.form.get('bio_fr', '').strip()
        bio_de = request.form.get('bio_de', '').strip()
        twitter = request.form.get('twitter', '').strip()
        linkedin = request.form.get('linkedin', '').strip()
        github = request.form.get('github', '').strip()
        website = request.form.get('website', '').strip()
        is_admin = 1 if request.form.get('is_admin') == 'on' else 0
        
        # Validation
        if not all([name, email, password]):
            flash('Name, email, and password are required', 'error')
            return render_template('admin/new_author.html', form_data=request.form)

        if len(password) < 12:
            flash('Password must be at least 12 characters long.', 'error')
            return render_template('admin/new_author.html', form_data=request.form)

        db = get_db()

        # Check if author already exists
        existing = db.execute('SELECT id FROM authors WHERE name = ? OR email = ?', (name, email)).fetchone()
        if existing:
            flash('An author with this name or email already exists', 'error')
            return render_template('admin/new_author.html', form_data=request.form)
        
        # Create author
        try:
            from werkzeug.security import generate_password_hash
            hashed_password = generate_password_hash(password)
            
            db.execute('''
                INSERT INTO authors (name, email, password, is_admin, bio_en, bio_fr, bio_de, twitter, linkedin, github, website)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (name, email, hashed_password, is_admin, bio_en, bio_fr, bio_de, twitter, linkedin, github, website))
            db.commit()
            
            # Get the new author's ID and save image if provided
            new_author = db.execute('SELECT id FROM authors WHERE name = ?', (name,)).fetchone()
            if new_author and 'profile_image' in request.files:
                file = request.files['profile_image']
                if file and file.filename:
                    image_filename = save_author_image(file, new_author['id'])
                    if image_filename:
                        db.execute('UPDATE authors SET profile_image = ? WHERE id = ?', (image_filename, new_author['id']))
                        db.commit()
            
            flash(f'Author "{name}" created successfully!', 'success')
            return redirect(url_for('admin_authors'))
        except Exception as e:
            flash(f'Error creating author: {str(e)}', 'error')
            return render_template('admin/new_author.html', form_data=request.form)
    
    return render_template('admin/new_author.html', form_data={})


@app.route('/admin/authors/edit/<int:author_id>', methods=['GET', 'POST'])
@login_required
def admin_edit_author(author_id):
    """Edit an author."""
    db = get_db()
    author = db.execute('SELECT * FROM authors WHERE id = ?', (author_id,)).fetchone()
    
    if not author:
        flash('Author not found', 'error')
        return redirect(url_for('admin_authors'))
    # Only admins or the author themselves can edit
    if not session.get('is_admin') and author['id'] != session.get('user_id'):
        abort(403)
    
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        email = request.form.get('email', '').strip()
        password = request.form.get('password', '').strip()
        bio_en = request.form.get('bio_en', '').strip()
        bio_fr = request.form.get('bio_fr', '').strip()
        bio_de = request.form.get('bio_de', '').strip()
        twitter = request.form.get('twitter', '').strip()
        linkedin = request.form.get('linkedin', '').strip()
        github = request.form.get('github', '').strip()
        website = request.form.get('website', '').strip()
        is_admin = 1 if request.form.get('is_admin') == 'on' else 0
        if not session.get('is_admin'):
            is_admin = author['is_admin']  # Non-admins cannot elevate
        
        # Validation
        if not all([name, email]):
            flash('Name and email are required', 'error')
            return render_template('admin/edit_author.html', author=author, form_data=request.form)
        
        # Check if name/email already exists (excluding current author)
        existing = db.execute(
            'SELECT id FROM authors WHERE (name = ? OR email = ?) AND id != ?', 
            (name, email, author_id)
        ).fetchone()
        if existing:
            flash('An author with this name or email already exists', 'error')
            return render_template('admin/edit_author.html', author=author, form_data=request.form)
        
        if password and len(password) < 12:
            flash('Password must be at least 12 characters long.', 'error')
            return render_template('admin/edit_author.html', author=author, form_data=request.form)

        # Update author
        try:
            if password:
                from werkzeug.security import generate_password_hash
                hashed_password = generate_password_hash(password)
                db.execute('''
                    UPDATE authors SET 
                        name = ?, email = ?, password = ?, is_admin = ?,
                        bio_en = ?, bio_fr = ?, bio_de = ?, 
                        twitter = ?, linkedin = ?, github = ?, website = ?
                    WHERE id = ?
                ''', (name, email, hashed_password, is_admin, bio_en, bio_fr, bio_de, twitter, linkedin, github, website, author_id))
            else:
                db.execute('''
                    UPDATE authors SET 
                        name = ?, email = ?, is_admin = ?,
                        bio_en = ?, bio_fr = ?, bio_de = ?, 
                        twitter = ?, linkedin = ?, github = ?, website = ?
                    WHERE id = ?
                ''', (name, email, is_admin, bio_en, bio_fr, bio_de, twitter, linkedin, github, website, author_id))
            
            # Handle image upload
            if 'profile_image' in request.files:
                file = request.files['profile_image']
                if file and file.filename:
                    image_filename = save_author_image(file, author_id)
                    if image_filename:
                        db.execute('UPDATE authors SET profile_image = ? WHERE id = ?', (image_filename, author_id))
            
            db.commit()
            flash(f'Author "{name}" updated successfully!', 'success')
            return redirect(url_for('admin_authors'))
        except Exception as e:
            flash(f'Error updating author: {str(e)}', 'error')
            return render_template('admin/edit_author.html', author=author, form_data=request.form)
    
    return render_template('admin/edit_author.html', author=author, form_data=author)


@app.route('/admin/authors/delete/<int:author_id>', methods=['POST'])
@login_required
@admin_required
def admin_delete_author(author_id):
    """Delete an author."""
    db = get_db()
    author = db.execute('SELECT * FROM authors WHERE id = ?', (author_id,)).fetchone()
    
    if not author:
        flash('Author not found', 'error')
        return redirect(url_for('admin_authors'))
    
    # Don't allow deleting if there are posts by this author
    posts = db.execute('SELECT COUNT(*) as count FROM posts WHERE author = ?', (author['name'],)).fetchone()
    if posts['count'] > 0:
        flash(f'Cannot delete author "{author["name"]}" - they have {posts["count"]} post(s). Delete or reassign posts first.', 'error')
        return redirect(url_for('admin_authors'))
    
    try:
        db.execute('DELETE FROM authors WHERE id = ?', (author_id,))
        db.commit()
        flash(f'Author "{author["name"]}" deleted successfully!', 'success')
    except Exception as e:
        flash(f'Error deleting author: {str(e)}', 'error')
    
    return redirect(url_for('admin_authors'))


@app.route('/admin/settings', methods=['GET', 'POST'])
@login_required
@admin_required
def admin_settings():
    """Manage blog settings."""
    if request.method == 'POST':
        try:
            # Save all settings
            settings_map = {
                'blog_title': request.form.get('blog_title', ''),
                'blog_title_en': request.form.get('blog_title_en', ''),
                'blog_title_fr': request.form.get('blog_title_fr', ''),
                'blog_title_de': request.form.get('blog_title_de', ''),
                'blog_subtitle_en': request.form.get('blog_subtitle_en', ''),
                'blog_subtitle_fr': request.form.get('blog_subtitle_fr', ''),
                'blog_subtitle_de': request.form.get('blog_subtitle_de', ''),
                'blog_description_en': request.form.get('blog_description_en', ''),
                'blog_description_fr': request.form.get('blog_description_fr', ''),
                'blog_description_de': request.form.get('blog_description_de', ''),
                'meta_keywords_en': request.form.get('meta_keywords_en', ''),
                'meta_keywords_fr': request.form.get('meta_keywords_fr', ''),
                'meta_keywords_de': request.form.get('meta_keywords_de', ''),
                'blog_url': request.form.get('blog_url', ''),
                'admin_email': request.form.get('admin_email', ''),
                'contact_email': request.form.get('contact_email', ''),
                'social_twitter': request.form.get('social_twitter', ''),
                'social_linkedin': request.form.get('social_linkedin', ''),
                'social_github': request.form.get('social_github', ''),
                'social_facebook': request.form.get('social_facebook', ''),
                'analytics_code': request.form.get('analytics_code', ''),
                'items_per_page': request.form.get('items_per_page', '10'),
                'template_css': request.form.get('template_css', 'default.css'),
                'enable_comments': 'on' if request.form.get('enable_comments') == 'on' else 'off',
                'enabled_lang_en': 'on' if request.form.get('enabled_lang_en') == 'on' else 'off',
                'enabled_lang_fr': 'on' if request.form.get('enabled_lang_fr') == 'on' else 'off',
                'enabled_lang_de': 'on' if request.form.get('enabled_lang_de') == 'on' else 'off',
                'disclaimer_page_en': request.form.get('disclaimer_page_en', ''),
                'disclaimer_page_fr': request.form.get('disclaimer_page_fr', ''),
                'disclaimer_page_de': request.form.get('disclaimer_page_de', ''),
            }
            
            for key, value in settings_map.items():
                set_setting(key, value)
            
            # Handle favicon upload
            if 'favicon' in request.files:
                file = request.files['favicon']
                if file and file.filename:
                    # Save favicon
                    filename = secure_filename('favicon.ico')
                    filepath = os.path.join('static', filename)
                    
                    try:
                        # If it's an image, convert to ICO
                        if file.filename.lower().endswith(('.png', '.jpg', '.jpeg')):
                            img = _safe_open_image(file.stream)
                            # Convert any mode to RGB for compatibility
                            if img.mode != 'RGB':
                                img = img.convert('RGB')
                            img = img.resize((32, 32), Image.Resampling.LANCZOS)
                            img.save(filepath, format='ICO')
                        else:
                            file.save(filepath)
                        
                        set_setting('favicon', filename)
                    except Exception as e:
                        flash(f'Error saving favicon: {str(e)}', 'error')
            
            flash('Settings saved successfully!', 'success')
            return redirect(url_for('admin_settings'))
        except Exception as e:
            flash(f'Error saving settings: {str(e)}', 'error')
    
    # Get all settings
    db = get_db()
    settings_rows = db.execute('SELECT key, value FROM settings').fetchall()
    settings = {row['key']: row['value'] for row in settings_rows}

    pages_by_language = {}
    for code in LANGUAGES:
        pages_by_language[code] = db.execute(
            "SELECT id, title, slug FROM pages WHERE language = ? AND status = 'published' ORDER BY title",
            (code,)
        ).fetchall()
    
    return render_template('admin/settings.html', settings=settings, languages=LANGUAGES, pages_by_language=pages_by_language)


@app.route('/admin/api/export-database')
@login_required
@admin_required
@limiter.limit('5 per day')  # Prevent abuse of database exports
def api_export_database():
    """Export database to JSON for backup."""
    try:
        db = get_db()
        
        # Get all tables
        tables = db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
        
        export_data = {
            'export_date': datetime.now().isoformat(),
            'tables': {}
        }
        
        # Derived tables (FTS index, schema_version) are rebuilt on import, never backed up
        skip = derived_tables(db)

        # Export each table
        for table_row in tables:
            table_name = table_row['name']
            if table_name in skip:
                continue
            
            # Get column names
            columns_info = db.execute(f"PRAGMA table_info({table_name})").fetchall()
            columns = [col['name'] for col in columns_info]
            
            # Get all rows
            rows = db.execute(f"SELECT * FROM {table_name}").fetchall()
            
            # Convert to list of dictionaries
            export_data['tables'][table_name] = {
                'columns': columns,
                'rows': [dict(row) for row in rows]
            }
        
        # Convert to JSON
        json_data = json.dumps(export_data, indent=2, default=str)
        
        # Create response with download headers
        response = make_response(json_data)
        response.headers['Content-Type'] = 'application/json'
        response.headers['Content-Disposition'] = f'attachment; filename=blog_backup_{datetime.now().strftime("%Y%m%d_%H%M%S")}.json'
        
        return response
        
    except Exception:
        app.logger.exception("Export error")
        return jsonify({'success': False, 'message': 'An internal error occurred while exporting the database.'}), 500


@app.route('/admin/api/purge-old-views', methods=['POST'])
@login_required
@admin_required
@limiter.limit('10 per day')
def api_purge_old_views():
    """Manually trigger purge of post_views older than 30 days."""
    try:
        db = get_db()
        result = db.execute('''
            DELETE FROM post_views
            WHERE viewed_at < datetime('now', '-30 days')
        ''')
        deleted_count = result.rowcount
        db.commit()
        
        return jsonify({
            'success': True,
            'deleted': deleted_count,
            'message': f'Purged {deleted_count} entries older than 30 days'
        })
    except Exception as e:
        app.logger.exception("Failed to purge old post views")
        return jsonify({
            'success': False,
            'error': 'An internal error occurred while purging old views.'
        }), 500


        def _quote_sqlite_identifier(identifier: str) -> str:
            return '"' + identifier.replace('"', '""') + '"'

@app.route('/admin/api/import-database', methods=['POST'])
@login_required
@admin_required
@limiter.limit('5 per day')  # Prevent abuse of database imports
def api_import_database():
        trusted_tables = {row['name'] for row in valid_tables_rows}
        valid_tables = trusted_tables - skip
    try:
        if 'file' not in request.files:
            return jsonify({'success': False, 'message': 'No file provided'}), 400
        
        def _quote_sqlite_identifier(name):
            """Safely quote a SQLite identifier (table/column name)."""
                db.execute(f"DELETE FROM {_quote_sqlite_identifier(table_name)}")

        file = request.files['file']
        if file.filename == '':
            return jsonify({'success': False, 'message': 'No file selected'}), 400
        
        erase = request.form.get('erase', 'false') == 'true'
        
        # Read JSON data
        trusted_table_columns = {}
        for safe_table_name in valid_tables:
            trusted_table_columns[safe_table_name] = {
                col['name']
                for col in db.execute(f'PRAGMA table_info("{safe_table_name.replace(chr(34), chr(34) * 2)}")').fetchall()
            }
        try:
            import_data = json.load(file)
            trusted_table_name = table_name
        except json.JSONDecodeError:
            # Build whitelist/map of valid columns for this table from schema
            for safe_table_name in valid_tables:
                quoted_table = f'"{safe_table_name.replace(chr(34), chr(34) * 2)}"'
                db.execute(f"DELETE FROM {quoted_table}")
            ).fetchall()
            valid_columns_map = {col['name']: col['name'] for col in pragma_rows}
        valid_tables_rows = db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                safe_table_name = _quote_sqlite_identifier(table_name)
                db.execute(f"DELETE FROM {safe_table_name}")
                input_columns = list(row.keys())
        valid_tables = {row['name'] for row in valid_tables_rows} - skip
                invalid_cols = [c for c in input_columns if c not in valid_columns_map]
        # If erase option is checked, delete all data from tables
        if erase:
            safe_table_name = table_name
            valid_columns = trusted_table_columns[safe_table_name]
            quoted_table = f'"{safe_table_name.replace(chr(34), chr(34) * 2)}"'
                quoted_table = _quote_sqlite_identifier(trusted_table_name)
                    f"PRAGMA table_info({_quote_sqlite_identifier(table_name)})"
                ).fetchall()

                        f"INSERT INTO {quoted_table} ({col_list}) VALUES ({placeholders})",
        imported_count = 0
            safe_table_name = _quote_sqlite_identifier(table_name)
        for table_name, table_data in import_data.get('tables', {}).items():
            # Older backups contain FTS internals; restoring those corrupts search. Rebuilt below.
                        f"INSERT OR REPLACE INTO {quoted_table} ({col_list}) VALUES ({placeholders})",
                continue
            # Validate table name against actual schema
                quoted_columns = [f'"{c.replace(chr(34), chr(34) * 2)}"' for c in columns]
                col_list = ','.join(quoted_columns)
                return jsonify({'success': False, 'message': f'Unknown table: {table_name}'}), 400

            # Build whitelist of valid columns for this table
                        f"INSERT INTO {quoted_table} ({col_list}) VALUES ({placeholders})",
                quoted_table_name = _quote_sqlite_identifier(table_name)
                col['name']
                for col in db.execute(f"PRAGMA table_info({table_name})").fetchall()
            }
                        f"INSERT OR REPLACE INTO {quoted_table} ({col_list}) VALUES ({placeholders})",
            rows = table_data.get('rows', [])

                quoted_columns = [_quote_sqlite_identifier(c) for c in columns]
                col_list = ','.join(quoted_columns)
                        f"INSERT OR REPLACE INTO {quoted_table_name} ({col_list}) VALUES ({placeholders})",
                # Validate every column name against the actual table schema
                invalid_cols = [c for c in columns if c not in valid_columns]
                        f"INSERT INTO {safe_table_name} ({col_list}) VALUES ({placeholders})",
                    return jsonify({'success': False, 'message': f'Unknown columns in {table_name}: {invalid_cols}'}), 400

                values = list(row.values())
                placeholders = ','.join(['?' for _ in columns])
                        f"INSERT OR REPLACE INTO {safe_table_name} ({col_list}) VALUES ({placeholders})",

                if erase:
                    db.execute(
                        f"INSERT INTO {table_name} ({col_list}) VALUES ({placeholders})",
                        values
                    )
                else:
                    db.execute(
                        f"INSERT OR REPLACE INTO {table_name} ({col_list}) VALUES ({placeholders})",
                        values
                    )
                imported_count += 1

        rebuild_fts(db)
        db.commit()
        
        message = f'Successfully imported {imported_count} records'
        if erase:
            message += ' (database was erased first)'
        
        return jsonify({'success': True, 'message': message})
        
    except Exception as e:
        print(f"Import error: {str(e)}")
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'message': 'An internal error occurred while importing the database.'}), 500


@app.route('/admin/statistics')
@login_required
def admin_statistics():
    """Statistics dashboard for blog analytics."""
    # Get summary
    summary = get_dashboard_summary()
    
    # Get most viewed posts
    most_viewed = get_most_viewed_posts(limit=10)
    most_viewed_list = []
    for post in most_viewed:
        most_viewed_list.append({
            'title': post['title'],
            'slug': post['slug'],
            'language': post['language'],
            'author': post['author'],
            'views': post['views']
        })
    
    # Get traffic sources
    traffic_data = get_traffic_sources(days=30)
    traffic_sources = traffic_data['sources']
    other_referrers = traffic_data['other_details']
    
    # Get reading patterns (hourly)
    reading_patterns = get_reading_patterns(days=7)

    # Get top helpful and not helpful posts
    top_helpful = get_top_helpful_posts(limit=10)
    top_helpful_list = []
    for post in top_helpful:
        top_helpful_list.append({
            'title': post['title'],
            'slug': post['slug'],
            'language': post['language'],
            'author': post['author'],
            'helpful_count': post['helpful_count'],
            'not_helpful_count': post['not_helpful_count'],
            'total_reactions': post['total_reactions']
        })

    top_not_helpful = get_top_not_helpful_posts(limit=10)
    top_not_helpful_list = []
    for post in top_not_helpful:
        top_not_helpful_list.append({
            'title': post['title'],
            'slug': post['slug'],
            'language': post['language'],
            'author': post['author'],
            'helpful_count': post['helpful_count'],
            'not_helpful_count': post['not_helpful_count'],
            'total_reactions': post['total_reactions']
        })

    return render_template('admin/statistics.html',
                         summary=summary,
                         most_viewed=most_viewed_list,
                         traffic_sources=traffic_sources,
                         other_referrers=other_referrers,
                         reading_patterns=reading_patterns,
                         top_helpful=top_helpful_list,
                         top_not_helpful=top_not_helpful_list,
                         languages=LANGUAGES)


@app.route('/admin/api/post-stats/<int:post_id>')
@login_required
@limiter.limit('30 per minute')  # Allow frequent stats checks
def api_post_stats(post_id):
    """Get detailed stats for a specific post."""
    db = get_db()
    
    # Get post details
    post = db.execute('SELECT id, title, slug FROM posts WHERE id = ?', (post_id,)).fetchone()
    if not post:
        return {'error': 'Post not found'}, 404
    
    views = get_post_view_count(post_id)
    
    # Get last 7 days view trend
    view_trend = db.execute('''
        SELECT DATE(viewed_at) as date, COUNT(*) as count
        FROM post_views
        WHERE post_id = ?
        AND viewed_at >= datetime('now', '-7 days')
        GROUP BY DATE(viewed_at)
        ORDER BY date
    ''', (post_id,)).fetchall()
    
    trend_data = [{'date': row['date'], 'views': row['count']} for row in view_trend]
    
    return {
        'post_id': post['id'],
        'title': post['title'],
        'total_views': views,
        'trend': trend_data
    }


@app.route('/admin/api/autosave', methods=['POST'])
@login_required
@limiter.limit('60 per minute')  # Allow frequent autosaves
def api_autosave():
    """Auto-save post draft to prevent data loss."""
    try:
        data = request.get_json()
        if not data:
            return jsonify({'success': False, 'message': 'No data provided'}), 400
            
        post_id = data.get('post_id')
        title = data.get('title', '').strip()
        content = data.get('content', '').strip()
        slug = data.get('slug', '').strip()
        excerpt = data.get('excerpt', '').strip()
        language = data.get('language', 'en')
        author = data.get('author', session.get('user_name'))
        
        db = get_db()
        current_author = session.get('user_name')
        is_admin_user = bool(session.get('is_admin'))
        
        # Validate minimum data
        if not title and not content:
            return jsonify({'success': False, 'message': 'No content to save'}), 400
        
        # Use a default slug if empty
        if not slug:
            slug = 'untitled-' + datetime.now().strftime('%Y%m%d%H%M%S')
        
        if post_id:
            # Update existing post
            existing = db.execute('SELECT * FROM posts WHERE id = ?', (post_id,)).fetchone()
            if not existing:
                return jsonify({'success': False, 'message': 'Post not found'}), 404
            
            # Only admins or the post author can update
            if not is_admin_user and existing['author'] != current_author:
                return jsonify({'success': False, 'message': 'Unauthorized'}), 403
            
            db.execute('''
                UPDATE posts 
                SET title = ?, slug = ?, content = ?, excerpt = ?, language = ?, 
                    author = ?, updated_at = ?
                WHERE id = ?
            ''', (title, slug, content, excerpt, language, author, datetime.now().isoformat(), post_id))
            db.commit()
            
            return jsonify({'success': True, 'message': 'Draft saved', 'post_id': post_id})
        else:
            # Create new draft post
            # Check for existing draft with same slug
            existing = db.execute('''
                SELECT id FROM posts WHERE slug = ? AND language = ? AND status = 'draft'
            ''', (slug, language)).fetchone()
            
            if existing:
                # Update existing draft
                db.execute('''
                    UPDATE posts 
                    SET title = ?, content = ?, excerpt = ?, author = ?, updated_at = ?
                    WHERE id = ?
                ''', (title, content, excerpt, author, datetime.now().isoformat(), existing['id']))
                db.commit()
                return jsonify({'success': True, 'message': 'Draft updated', 'post_id': existing['id']})
            else:
                # Create new draft
                cursor = db.execute('''
                    INSERT INTO posts (title, slug, content, excerpt, language, status, 
                                     publish_date, author, created_at, updated_at, featured)
                    VALUES (?, ?, ?, ?, ?, 'draft', ?, ?, ?, ?, 0)
                ''', (title, slug, content, excerpt, language, 
                      datetime.now().isoformat(), author, 
                      datetime.now().isoformat(), datetime.now().isoformat()))
                db.commit()
                
                return jsonify({'success': True, 'message': 'Draft created', 'post_id': cursor.lastrowid})
                
    except Exception as e:
        print(f"Auto-save error: {str(e)}")
        import traceback
        traceback.print_exc()
        return jsonify({'success': False, 'message': 'An internal error occurred while auto-saving.'}), 500


@app.route('/admin/about')
@login_required
def admin_about():
    """About page for the admin area."""
    repo_url = "https://github.com/JMousqueton/Yet-Another-Blog"
    highlights = [
        {"icon": "fa-language", "title": "Multilingual", "text": "English, French, German with JSON-based i18n and fallbacks."},
        {"icon": "fa-gauge-high", "title": "Performance", "text": "AMP support, lazy-loading images, smooth transitions, and optimized assets."},
        {"icon": "fa-shield-alt", "title": "Security", "text": "CSRF protection, rate limiting, CSP headers, and secure auth."},
        {"icon": "fa-database", "title": "Data Safety", "text": "Export/import scripts, scheduled publishing, and backups."},
        {"icon": "fa-pen", "title": "Authoring", "text": "WYSIWYG editor, featured posts, drafts/scheduled posts, and media."},
        {"icon": "fa-rss", "title": "Reach", "text": "Per-language RSS, SEO metadata, sitemaps, and social sharing."},
        {"icon": "fa-comments", "title": "Comments Moderation", "text": "Bulk and single comment approval, deletion, and anti-spam features."},
        {"icon": "fa-envelope", "title": "Contact Messages", "text": "Admin inbox for user messages, mark as read/unread, and delete."},
        {"icon": "fa-chart-bar", "title": "Statistics", "text": "Admin dashboard with post, comment, and author stats."},
    ]
    return render_template('admin/about.html', repo_url=repo_url, highlights=highlights)
