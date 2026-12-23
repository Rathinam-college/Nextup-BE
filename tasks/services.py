from pathlib import Path
import base64
import html
import json
import os
import re
import time
import uuid
import threading
from urllib.parse import unquote
import requests
from django.core.mail import send_mail, EmailMultiAlternatives, EmailMessage, get_connection
from email.mime.image import MIMEImage
from django.conf import settings
from django.utils import timezone
from django.db.models import Q
from .models import Notification, DispatchedEmailLog, ActivityLog, User, Task, TaskComment, UserDevice, UserSessionLog

try:
    import zoneinfo
except ImportError:
    from backports import zoneinfo


def get_india_current_time():
    """Returns the current datetime in India Standard Time (Asia/Kolkata)."""
    try:
        india_tz = zoneinfo.ZoneInfo('Asia/Kolkata')
    except Exception:
        import pytz
        india_tz = pytz.timezone('Asia/Kolkata')
    return timezone.now().astimezone(india_tz)


def is_india_work_day(dt=None):
    """
    Checks if a given datetime (or current IST time) is an active working day.
    Active Working Days: Monday to Saturday (Python weekday() 0 through 5).
    Weekly Holiday: Sunday (Python weekday() == 6).
    """
    if dt is None:
        dt = get_india_current_time()
    return dt.weekday() != 6


def is_sunday_holiday(dt=None):
    """
    Checks if a given datetime (or current IST time) is Sunday (weekly holiday).
    Sunday is a college holiday: automated notifications and emails are silenced.
    """
    if dt is None:
        dt = get_india_current_time()
    return dt.weekday() == 6


def is_within_india_work_hours(dt=None):
    """
    Checks if current India Standard Time (IST) is strictly within
    official working days and hours:
    - Working Days: Monday to Saturday (Monday=0 ... Saturday=5)
    - Weekly Holiday: Sunday (returns False)
    - Working Hours: 9:00 AM to 6:00 PM IST (540 through 1080 minutes)
    """
    now_ist = dt or get_india_current_time()
    if not is_india_work_day(now_ist):
        return False
    total_minutes = now_ist.hour * 60 + now_ist.minute
    return 540 <= total_minutes <= 1080  # 9:00 AM (540m) to 6:00 PM (1080m)


def parse_attachments_list(raw_value):
    """
    Parses a stored attachment_image field into a clean list of URLs/paths.
    Supports JSON arrays, newline/comma-separated strings, and single URLs.
    """
    if not raw_value:
        return []
    val = raw_value.strip() if isinstance(raw_value, str) else ''
    if not val:
        return []
    if val.startswith('[') and val.endswith(']'):
        try:
            parsed = json.loads(val)
            if isinstance(parsed, list):
                return [str(x).strip() for x in parsed if str(x).strip()]
        except Exception:
            pass
    if '\n' in val:
        return [x.strip() for x in val.split('\n') if x.strip()]
    if ',' in val:
        return [x.strip() for x in val.split(',') if x.strip()]
    return [val]


def serialize_attachments_list(attachments_list):
    """
    Serializes a list of attachment URLs into a single string for storage.
    Filters out duplicates and empty strings.
    """
    if not attachments_list:
        return ''
    clean_list = []
    for item in attachments_list:
        if isinstance(item, str) and item.strip() and item.strip() not in clean_list:
            clean_list.append(item.strip())
    if not clean_list:
        return ''
    return json.dumps(clean_list)


def save_task_attachment_image(image_input, task_id=None):
    """
    Saves an uploaded file or image (Base64 data URI, raw base64, or UploadedFile)
    into the server media folder: media/task_attachments/
    and returns its clean URL path: /media/task_attachments/<filename>.
    
    Supports:
    - Photos & Images: .jpg, .jpeg, .png, .webp, .gif
    - Documents: .pdf
    - Spreadsheets: .xlsx, .xls, .csv
    - Documents: .docx, .doc, .txt
    
    If image_input is already a saved URL, it is returned unchanged.
    If image_input is empty, returns empty string.
    """
    if not image_input:
        return ""

    # If it's already a saved media URL or external URL, return as-is
    if isinstance(image_input, str):
        image_input_str = image_input.strip()
        if not image_input_str:
            return ""
        if image_input_str.startswith('/media/') or image_input_str.startswith('http://') or image_input_str.startswith('https://'):
            return image_input_str

    # Target directory inside MEDIA_ROOT
    media_root = getattr(settings, 'MEDIA_ROOT', os.path.join(settings.BASE_DIR, 'media'))
    target_dir = os.path.join(media_root, 'task_attachments')
    os.makedirs(target_dir, exist_ok=True)

    timestamp = int(time.time())
    unique_suffix = uuid.uuid4().hex[:8]
    id_prefix = f"task_{task_id}" if task_id else "task"

    allowed_exts = ['.jpg', '.jpeg', '.png', '.webp', '.gif', '.pdf', '.xlsx', '.xls', '.csv', '.ppt', '.pptx', '.doc', '.docx', '.txt']

    # Case 1: UploadedFile (multipart/form-data upload)
    if hasattr(image_input, 'read') and hasattr(image_input, 'name'):
        ext = os.path.splitext(image_input.name)[1].lower() or '.jpg'
        if ext not in allowed_exts:
            if 'pdf' in ext:
                ext = '.pdf'
            elif 'pptx' in ext or 'presentation' in ext or 'powerpoint' in ext:
                ext = '.pptx'
            elif 'ppt' in ext:
                ext = '.ppt'
            elif 'xls' in ext or 'sheet' in ext:
                ext = '.xlsx'
            elif 'csv' in ext:
                ext = '.csv'
            else:
                ext = '.jpg'
        filename = f"{id_prefix}_{timestamp}_{unique_suffix}{ext}"
        file_path = os.path.join(target_dir, filename)
        try:
            with open(file_path, 'wb+') as dest:
                for chunk in image_input.chunks():
                    dest.write(chunk)
            return f"/media/task_attachments/{filename}"
        except Exception as e:
            print(f"⚠️ Error saving UploadedFile: {e}")
            return ""

    # Case 2: Base64 String (data:...;base64,...)
    if isinstance(image_input, str):
        data_str = image_input.strip()
        ext = '.jpg'
        base64_content = data_str

        # Parse data URL scheme e.g. "data:application/pdf;base64,...", "data:application/pdf;name=myfile.pdf;base64,..."
        # or "data:image/png;base64,..."
        header_match = re.match(r'^data:([^;]+)(?:;name=([^;]+))?;base64,(.+)$', data_str, re.DOTALL)
        if not header_match:
            header_match = re.match(r'^data:([^,]+),(.+)$', data_str, re.DOTALL)

        if header_match:
            mime = header_match.group(1).lower()
            orig_name = header_match.group(2) if len(header_match.groups()) >= 3 and header_match.group(2) else ''
            base64_content = header_match.group(header_match.lastindex)

            # Try to resolve ext from filename if provided
            if orig_name:
                orig_ext = os.path.splitext(unquote(orig_name))[1].lower()
                if orig_ext in allowed_exts:
                    ext = orig_ext

            if ext == '.jpg':
                if 'pdf' in mime:
                    ext = '.pdf'
                elif 'presentation' in mime or 'powerpoint' in mime or 'pptx' in mime:
                    ext = '.pptx'
                elif 'ppt' in mime:
                    ext = '.ppt'
                elif 'spreadsheet' in mime or 'xlsx' in mime or 'openxmlformats' in mime:
                    ext = '.xlsx'
                elif 'ms-excel' in mime or 'xls' in mime:
                    ext = '.xls'
                elif 'csv' in mime:
                    ext = '.csv'
                elif 'png' in mime:
                    ext = '.png'
                elif 'webp' in mime:
                    ext = '.webp'
                elif 'gif' in mime:
                    ext = '.gif'
                elif 'word' in mime or 'docx' in mime:
                    ext = '.docx'
                elif 'jpeg' in mime or 'jpg' in mime:
                    ext = '.jpg'
                elif 'text/plain' in mime:
                    ext = '.txt'
                elif 'application' in mime:
                    ext = '.pdf'
        elif data_str.startswith('data:') and ';base64,' in data_str:
            parts = data_str.split(';base64,', 1)
            base64_content = parts[1]

        try:
            file_bytes = base64.b64decode(base64_content)
            filename = f"{id_prefix}_{timestamp}_{unique_suffix}{ext}"
            file_path = os.path.join(target_dir, filename)
            with open(file_path, 'wb') as f:
                f.write(file_bytes)
            return f"/media/task_attachments/{filename}"
        except Exception as e:
            print(f"⚠️ Error decoding and saving base64 attachment: {e}")
            return data_str

    return ""



def build_branded_html_email(
    title,
    recipient_name,
    badge_text=None,
    badge_variant='primary',
    headline=None,
    intro_lines=None,
    details_dict=None,
    description_text=None,
    notes_callout=None,
    action_url="https://www.rguedu.in/nextup/",
    action_text="Open NextUp Portal",
    closing_text=None,
):
    """
    Constructs a responsive, cross-client HTML email template with NextUp and Rathinam logos,
    modern card layout, semantic badges, structured specifications, and clean footers.
    Compatible with Gmail (web/app), Outlook, Apple Mail, and mobile email clients.
    """
    safe_recipient = html.escape(str(recipient_name or "Team Member"))
    safe_title = html.escape(str(title or "NextUp Notification"))
    safe_headline = html.escape(str(headline or title or "NextUp Notification"))

    # Semantic badge styling
    badge_styles = {
        'urgent': 'background-color: #FEE2E2; color: #991B1B; border: 1px solid #FECACA;',
        'warning': 'background-color: #FEF3C7; color: #92400E; border: 1px solid #FDE68A;',
        'success': 'background-color: #DCFCE7; color: #166534; border: 1px solid #BBF7D0;',
        'purple': 'background-color: #EDE9FE; color: #6D28D9; border: 1px solid #DDD6FE;',
        'primary': 'background-color: #E0F2FE; color: #0369A1; border: 1px solid #BAE6FD;',
        'slate': 'background-color: #F1F5F9; color: #334155; border: 1px solid #CBD5E1;',
    }
    badge_style = badge_styles.get(badge_variant, badge_styles['primary'])

    badge_html = ""
    if badge_text:
        safe_badge = html.escape(str(badge_text))
        badge_html = f"""
        <div style="margin-bottom: 16px;">
          <span style="display: inline-block; padding: 5px 14px; border-radius: 9999px; font-size: 11px; font-weight: 700; letter-spacing: 0.6px; text-transform: uppercase; {badge_style}">
            {safe_badge}
          </span>
        </div>
        """

    # Intro paragraphs
    intro_html = ""
    if intro_lines:
        for line in intro_lines:
            line_str = str(line).strip()
            if line_str:
                intro_html += f"""<p style="margin: 0 0 14px 0; font-size: 15px; color: #334155; line-height: 1.6;">{line_str}</p>"""

    # Structured details table
    details_html = ""
    if details_dict and len(details_dict) > 0:
        rows_html = ""
        valid_items = [it for it in details_dict if (isinstance(it, (list, tuple)) and len(it) >= 2) or isinstance(it, dict)]
        for i, item in enumerate(valid_items):
            if isinstance(item, (list, tuple)):
                k, v = item[0], item[1]
            else:
                k = item.get('label') or item.get('key') or ''
                v = item.get('value') or ''

            k_safe = html.escape(str(k))
            v_raw = str(v)
            v_safe = html.escape(v_raw)

            # Auto-highlight pills for priority, overdue, or due today
            v_styled = v_safe
            upper_raw = v_raw.upper()
            if 'URGENT' in upper_raw or 'OVERDUE' in upper_raw:
                v_styled = f"""<span style="display: inline-block; background-color: #FEE2E2; color: #991B1B; padding: 2px 8px; border-radius: 4px; font-size: 12px; font-weight: 700; border: 1px solid #FECACA;">{v_safe}</span>"""
            elif 'DUE TODAY' in upper_raw or 'HIGH' in upper_raw or 'WARNING' in upper_raw:
                v_styled = f"""<span style="display: inline-block; background-color: #FEF3C7; color: #92400E; padding: 2px 8px; border-radius: 4px; font-size: 12px; font-weight: 700; border: 1px solid #FDE68A;">{v_safe}</span>"""
            elif 'CLOSED' in upper_raw or 'VERIFIED' in upper_raw or 'COMPLETE' in upper_raw or 'ONLINE' in upper_raw:
                v_styled = f"""<span style="display: inline-block; background-color: #DCFCE7; color: #166534; padding: 2px 8px; border-radius: 4px; font-size: 12px; font-weight: 700; border: 1px solid #BBF7D0;">{v_safe}</span>"""

            border_bottom = "border-bottom: 1px solid #E2E8F0;" if i < len(valid_items) - 1 else ""
            rows_html += f"""
            <tr>
              <td style="padding: 10px 14px; font-size: 13px; font-weight: 600; color: #64748B; width: 34%; vertical-align: top; {border_bottom}">
                {k_safe}
              </td>
              <td style="padding: 10px 14px; font-size: 13px; font-weight: 600; color: #0F172A; width: 66%; vertical-align: top; {border_bottom}">
                {v_styled}
              </td>
            </tr>
            """

        details_html = f"""
        <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="margin: 18px 0; background-color: #F8FAFC; border: 1px solid #E2E8F0; border-radius: 8px; border-collapse: separate; overflow: hidden;">
          {rows_html}
        </table>
        """

    # Description callout
    desc_html = ""
    if description_text and str(description_text).strip():
        safe_desc = html.escape(str(description_text).strip())
        desc_html = f"""
        <div style="margin: 18px 0; background-color: #F8FAFC; border-left: 4px solid #0284C7; border-radius: 4px; padding: 14px 16px;">
          <div style="font-size: 11px; font-weight: 700; text-transform: uppercase; letter-spacing: 0.6px; color: #0284C7; margin-bottom: 6px;">
            Task Description & Instructions
          </div>
          <div style="font-size: 14px; color: #334155; line-height: 1.6; white-space: pre-wrap;">{safe_desc}</div>
        </div>
        """

    # Notes / remarks callout (e.g. GM feedback or direct message)
    notes_html = ""
    if notes_callout and str(notes_callout).strip():
        safe_notes = html.escape(str(notes_callout).strip())
        notes_html = f"""
        <div style="margin: 18px 0; background-color: #FEFCE8; border: 1px solid #FEF08A; border-left: 4px solid #CA8A04; border-radius: 4px; padding: 14px 16px;">
          <div style="font-size: 11px; font-weight: 700; text-transform: uppercase; letter-spacing: 0.6px; color: #A16207; margin-bottom: 6px;">
            Remarks / Direct Message
          </div>
          <div style="font-size: 14px; color: #713F12; line-height: 1.6; font-style: italic;">"{safe_notes}"</div>
        </div>
        """

    # CTA Button
    cta_html = ""
    if action_url:
        safe_action_url = html.escape(str(action_url))
        safe_action_text = html.escape(str(action_text or "Open NextUp Portal"))
        cta_html = f"""
        <div style="margin: 28px 0 16px 0; text-align: center;">
          <a href="{safe_action_url}" target="_blank" style="display: inline-block; background-color: #0284C7; background: linear-gradient(135deg, #0284C7 0%, #0369A1 100%); color: #FFFFFF !important; text-decoration: none; font-size: 14px; font-weight: 700; padding: 13px 32px; border-radius: 8px; letter-spacing: 0.3px; box-shadow: 0 3px 10px rgba(2, 132, 199, 0.35);">
            {safe_action_text} &rarr;
          </a>
        </div>
        """

    # Closing text
    safe_closing = html.escape(str(closing_text or "Please ensure deliverables are planned and tracked according to this timeline on the NextUp portal."))
    now_ist_str = get_india_current_time().strftime('%d-%b-%Y %I:%M %p')

    # Full Email HTML Template with NextUp Logo & Rathinam Logo
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <meta http-equiv="X-UA-Compatible" content="IE=edge">
  <title>{safe_title}</title>
</head>
<body style="margin: 0; padding: 0; background-color: #F1F5F9; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; -webkit-font-smoothing: antialiased; -webkit-text-size-adjust: 100%; -ms-text-size-adjust: 100%;">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="background-color: #F1F5F9; padding: 24px 12px;">
    <tr>
      <td align="center">
        <!-- Main Container Card -->
        <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="max-width: 600px; background-color: #FFFFFF; border-radius: 12px; overflow: hidden; border: 1px solid #E2E8F0; box-shadow: 0 4px 18px rgba(15, 23, 42, 0.06); border-collapse: separate;">
          
          <!-- Header Bar with Logos -->
          <tr>
            <td style="background-color: #0F172A; background: linear-gradient(135deg, #0F172A 0%, #1E293B 100%); padding: 22px 28px; border-radius: 12px 12px 0 0;">
              <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">
                <tr>
                  <!-- Left: NextUp Logo -->
                  <td align="left" valign="middle" style="padding-right: 12px;">
                    <a href="https://www.rguedu.in/nextup/" target="_blank" style="text-decoration: none; display: inline-block;">
                      <table role="presentation" cellpadding="0" cellspacing="0" border="0">
                        <tr>
                          <td valign="middle">
                            <img src="https://www.rguedu.in/nextup/nextup-logo.png" alt="NextUp Enterprise" height="38" style="height: 38px; max-height: 38px; width: auto; max-width: 170px; display: block; border: 0; color: #FFFFFF; font-size: 20px; font-weight: 800; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;" />
                          </td>
                        </tr>
                      </table>
                    </a>
                  </td>
                  <!-- Right: Rathinam Logo -->
                  <td align="right" valign="middle">
                    <a href="https://rathinamcollege.edu.in/" target="_blank" style="text-decoration: none; display: inline-block;">
                      <img src="https://www.rguedu.in/nextup/rathinam-logo.png" alt="Rathinam Group" height="32" style="height: 32px; max-height: 32px; width: auto; max-width: 140px; display: block; border: 0; color: #CBD5E1; font-size: 13px; font-weight: 700; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;" />
                    </a>
                  </td>
                </tr>
                <tr>
                  <td colspan="2" style="padding-top: 10px;">
                    <div style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; font-size: 11px; font-weight: 600; letter-spacing: 0.8px; text-transform: uppercase; color: #94A3B8;">
                      Enterprise Workflow & Productivity Platform
                    </div>
                  </td>
                </tr>
              </table>
            </td>
          </tr>

          <!-- Email Content Body -->
          <tr>
            <td style="padding: 28px 28px 24px 28px;">
              {badge_html}

              <h1 style="margin: 0 0 16px 0; font-size: 20px; font-weight: 700; color: #0F172A; line-height: 1.35;">
                {safe_headline}
              </h1>

              <p style="margin: 0 0 14px 0; font-size: 15px; color: #334155; line-height: 1.6;">
                Hello <strong>{safe_recipient}</strong>,
              </p>

              {intro_html}

              {details_html}

              {desc_html}

              {notes_html}

              {cta_html}

              <p style="margin: 22px 0 0 0; font-size: 13px; color: #64748B; line-height: 1.5;">
                {safe_closing}
              </p>
            </td>
          </tr>

          <!-- Footer -->
          <tr>
            <td style="background-color: #F8FAFC; border-top: 1px solid #E2E8F0; border-radius: 0 0 12px 12px; padding: 18px 28px; text-align: center;">
              <p style="margin: 0 0 6px 0; font-size: 12px; font-weight: 700; color: #475569;">
                NextUp • Rathinam Group of Institutions
              </p>
              <p style="margin: 0 0 6px 0; font-size: 11px; color: #94A3B8;">
                Eachanari, Coimbatore, Tamil Nadu 641021
              </p>
              <p style="margin: 0; font-size: 11px; color: #CBD5E1;">
                Dispatched: {now_ist_str} IST • Automated operational notification • Please do not reply directly
              </p>
            </td>
          </tr>

        </table>
      </td>
    </tr>
  </table>
</body>
</html>"""


def render_plain_body_to_html(subject, body, recipient_name="Team Member", event_type=None, task=None):
    """
    Fallback parser that converts arbitrary plain-text email content into the
    NextUp branded HTML template, ensuring 100% of outgoing emails have the logo and design.
    """
    lower_subject = (subject or "").lower()
    lower_event = (event_type or "").lower()

    if 'urgent' in lower_subject or 'urgent' in lower_event or 'overdue' in lower_subject:
        badge_variant = 'urgent'
        badge_text = "🚨 URGENT DELIVERABLE"
    elif 'timeline' in lower_subject or 'timeline' in lower_event or 'reminder' in lower_subject:
        badge_variant = 'warning'
        badge_text = "⏰ TIMELINE REMINDER"
    elif 'verified' in lower_subject or 'approved' in lower_event or 'closed' in lower_subject:
        badge_variant = 'success'
        badge_text = "✅ TASK VERIFIED & CLOSED"
    elif 'check-in' in lower_subject or 'hourly' in lower_event:
        badge_variant = 'purple'
        badge_text = "⏰ HOURLY WORK CHECK-IN"
    elif 'comment' in lower_event or 'note' in lower_subject:
        badge_variant = 'primary'
        badge_text = "💬 WORKSPACE NOTE"
    else:
        badge_variant = 'primary'
        badge_text = "📋 NEXTUP NOTIFICATION"

    lines = (body or "").split('\n')
    intro_lines = []
    details_dict = []
    desc_lines = []
    in_desc = False

    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue
        # Skip horizontal dividers
        if set(line).issubset({'━', '-', '=', '_', '*'}) and len(line) >= 4:
            continue
        # Skip redundant greetings as template provides it
        if line.lower().startswith('hello ') and (',' in line or len(line) < 40):
            continue
        # Skip sign-offs covered by branded footer
        if line.lower().startswith('best regards') or line.lower().startswith('thank you'):
            continue
        if 'tasktracker enterprise' in line.lower() or 'nextup enterprise' in line.lower():
            continue

        if line.lower().startswith('description:') or line.lower().startswith('task description:'):
            in_desc = True
            continue

        if in_desc:
            desc_lines.append(line)
            continue

        # Check for bullet points: "• Key: Value" or "- Key: Value"
        bullet_match = re.match(r'^[•\-\*]\s*([^:]+):\s*(.*)$', line)
        if bullet_match:
            details_dict.append((bullet_match.group(1).strip(), bullet_match.group(2).strip()))
            continue

        intro_lines.append(html.escape(line))

    description_text = "\n".join(desc_lines).strip() if desc_lines else None

    # Enrich from task object if available and no bullet points found
    if task and not details_dict:
        details_dict.append(("Task Title", task.title))
        if task.department:
            details_dict.append(("Department", f"{task.department.name} ({task.department.code})"))
        details_dict.append(("Priority", task.get_priority_display()))
        details_dict.append(("Target Timeline", format_timeline_text(task.due_date)))
        details_dict.append(("Status", task.get_status_display()))

    return build_branded_html_email(
        title=subject,
        recipient_name=recipient_name,
        badge_text=badge_text,
        badge_variant=badge_variant,
        headline=subject,
        intro_lines=intro_lines if intro_lines else None,
        details_dict=details_dict if details_dict else None,
        description_text=description_text,
        action_url="https://www.rguedu.in/nextup/",
        action_text="Open NextUp Portal"
    )


def sync_email_credentials():
    """
    Synchronizes SMTP configuration from all persistent storage locations:
    1. settings.BASE_DIR / 'email_config.json'
    2. settings.MEDIA_ROOT / 'email_config.json' (persistent volume)
    3. settings.BASE_DIR / '.env'
    4. ActivityLog persistent record in database
    Guarantees cross-worker consistency and protects against worker memory wipe.
    """
    base_dir = Path(settings.BASE_DIR)
    media_dir = Path(getattr(settings, 'MEDIA_ROOT', base_dir / 'media'))
    config_paths = [
        base_dir / 'email_config.json',
        media_dir / 'email_config.json',
    ]
    for p in config_paths:
        try:
            if p.exists():
                with open(p, 'r', encoding='utf-8') as f:
                    cfg = json.load(f)
                    user = cfg.get('email_host_user', '').strip()
                    pwd = cfg.get('email_host_password', '').strip()
                    if user and '@' in user:
                        settings.EMAIL_HOST_USER = user
                    if pwd:
                        settings.EMAIL_HOST_PASSWORD = pwd
                        settings.EMAIL_BACKEND = 'django.core.mail.backends.smtp.EmailBackend'
                        os.environ['EMAIL_HOST_PASSWORD'] = pwd
                        os.environ['EMAIL_BACKEND'] = settings.EMAIL_BACKEND
                    if cfg.get('email_host'):
                        settings.EMAIL_HOST = cfg['email_host'].strip()
                    if cfg.get('email_port'):
                        settings.EMAIL_PORT = int(cfg['email_port'])
                    if 'email_use_tls' in cfg:
                        settings.EMAIL_USE_TLS = bool(cfg['email_use_tls'])
                    if cfg.get('default_from_email'):
                        settings.DEFAULT_FROM_EMAIL = cfg['default_from_email'].strip()
                    if pwd:
                        break
        except Exception as e:
            print(f"⚠️ Warning syncing email config from {p}: {e}")

    # Fallback to database ActivityLog if password not yet in settings
    if not getattr(settings, 'EMAIL_HOST_PASSWORD', ''):
        try:
            latest_cfg_log = ActivityLog.objects.filter(action='PERSISTENT_SMTP_CONFIG').order_by('-timestamp').first()
            if latest_cfg_log and latest_cfg_log.details:
                cfg = json.loads(latest_cfg_log.details)
                user = cfg.get('email_host_user', '').strip()
                pwd = cfg.get('email_host_password', '').strip()
                if user and '@' in user:
                    settings.EMAIL_HOST_USER = user
                if pwd:
                    settings.EMAIL_HOST_PASSWORD = pwd
                    settings.EMAIL_BACKEND = 'django.core.mail.backends.smtp.EmailBackend'
                    os.environ['EMAIL_HOST_PASSWORD'] = pwd
                    os.environ['EMAIL_BACKEND'] = settings.EMAIL_BACKEND
                if cfg.get('email_host'):
                    settings.EMAIL_HOST = cfg['email_host'].strip()
                if cfg.get('email_port'):
                    settings.EMAIL_PORT = int(cfg['email_port'])
                if 'email_use_tls' in cfg:
                    settings.EMAIL_USE_TLS = bool(cfg['email_use_tls'])
                if cfg.get('default_from_email'):
                    settings.DEFAULT_FROM_EMAIL = cfg['default_from_email'].strip()
        except Exception as e:
            print(f"⚠️ Warning syncing email config from DB: {e}")

    # Fallback default sender
    if not getattr(settings, 'EMAIL_HOST_USER', '') or '@' not in getattr(settings, 'EMAIL_HOST_USER', ''):
        settings.EMAIL_HOST_USER = 'nextupnotification@gmail.com'
    if not getattr(settings, 'DEFAULT_FROM_EMAIL', '') or '@' not in getattr(settings, 'DEFAULT_FROM_EMAIL', ''):
        settings.DEFAULT_FROM_EMAIL = 'nextupnotification@gmail.com'


def send_branded_email(subject, plain_text, recipient_email, html_body=None, from_email=None, force=False):
    """
    Dispatches a branded HTML email with NextUp and Rathinam logos.
    Enforces pure HTML content type (text/html) so email clients like Microsoft Outlook,
    Exchange Online, and Gmail always render the rich card design and never fall back to plain text.

    CRITICAL SUNDAY POLICY: Sunday is an official weekly holiday.
    No emails are sent to users on Sunday unless explicitly forced (force=True).
    """
    # Sunday weekly holiday check: Strictly suppress outbound emails to users
    if not force and is_sunday_holiday():
        print(f"[Email] 🏖️ Sunday Holiday: Outbound email to {recipient_email} strictly suppressed ('{subject}').")
        return False

    try:
        sync_email_credentials()

        if not recipient_email or '@tasktracker.enterprise' in recipient_email:
            print(f"[Email] Skipping non-routable simulation recipient: {recipient_email}")
            return False

        sender = getattr(settings, 'EMAIL_HOST_USER', '') or getattr(settings, 'DEFAULT_FROM_EMAIL', '') or from_email or 'nextupnotification@gmail.com'

        final_html = html_body
        if not final_html:
            rec_name = recipient_email.split('@')[0].capitalize()
            final_html = render_plain_body_to_html(subject=subject, body=plain_text, recipient_name=rec_name)

        # Build connection dynamically if password exists to guarantee SMTP delivery
        host_pwd = getattr(settings, 'EMAIL_HOST_PASSWORD', '')
        connection = None
        if host_pwd:
            connection = get_connection(
                backend='django.core.mail.backends.smtp.EmailBackend',
                host=getattr(settings, 'EMAIL_HOST', 'smtp.gmail.com'),
                port=getattr(settings, 'EMAIL_PORT', 587),
                username=getattr(settings, 'EMAIL_HOST_USER', 'nextupnotification@gmail.com'),
                password=host_pwd,
                use_tls=getattr(settings, 'EMAIL_USE_TLS', True),
                fail_silently=False,
            )

        # Embed logos as inline CID attachments so Outlook & webmail never block them
        base_dir = Path(settings.BASE_DIR)
        media_dir = Path(getattr(settings, 'MEDIA_ROOT', base_dir / 'media'))
        nextup_logo_path = media_dir / 'nextup-logo.png'
        rathinam_logo_path = media_dir / 'rathinam-logo.png'

        cid_attachments = []
        if nextup_logo_path.exists():
            try:
                with open(nextup_logo_path, 'rb') as f:
                    img = MIMEImage(f.read())
                    img.add_header('Content-ID', '<nextup_logo>')
                    img.add_header('Content-Disposition', 'inline', filename='nextup-logo.png')
                    cid_attachments.append(img)
                    final_html = final_html.replace('https://www.rguedu.in/nextup/nextup-logo.png', 'cid:nextup_logo')
            except Exception as e:
                print(f"[Email] Notice embedding nextup-logo CID: {e}")

        if rathinam_logo_path.exists():
            try:
                with open(rathinam_logo_path, 'rb') as f:
                    img = MIMEImage(f.read())
                    img.add_header('Content-ID', '<rathinam_logo>')
                    img.add_header('Content-Disposition', 'inline', filename='rathinam-logo.png')
                    cid_attachments.append(img)
                    final_html = final_html.replace('https://www.rguedu.in/nextup/rathinam-logo.png', 'cid:rathinam_logo')
            except Exception as e:
                print(f"[Email] Notice embedding rathinam-logo CID: {e}")

        # Enforce HTML content type so Exchange Online / Outlook renders the full card design
        msg = EmailMessage(
            subject=subject,
            body=final_html,
            from_email=sender,
            to=[recipient_email],
            connection=connection,
        )
        msg.content_subtype = "html"
        for inline_img in cid_attachments:
            msg.attach(inline_img)

        msg.extra_headers['X-Mailer'] = 'NextUp-Enterprise-Notification-Service'
        msg.extra_headers['Auto-Submitted'] = 'auto-generated'
        msg.send(fail_silently=False)
        print(f"[Email] Successfully dispatched branded HTML email to {recipient_email}")
        return True
    except Exception as e:
        print(f"⚠️ Email dispatch error to {recipient_email}: {e}")
        return False


def _async_send_mail(subject, body, from_email, recipient_email, html_body=None, force=False):
    """Worker function executed in background thread to avoid blocking concurrent web requests."""
    send_branded_email(
        subject=subject,
        plain_text=body,
        recipient_email=recipient_email,
        html_body=html_body,
        from_email=from_email,
        force=force,
    )



def send_expo_push_notification(tokens, title, body, data=None):
    """
    Sends native mobile push notifications via Expo Push Notification API.
    Dispatches in a background daemon thread so it never blocks Django response.
    """
    if not tokens:
        return
    if isinstance(tokens, str):
        tokens = [tokens]
    
    valid_tokens = [
        t.strip() for t in tokens 
        if t and isinstance(t, str) and (t.startswith('ExponentPushToken[') or t.startswith('ExpoPushToken['))
    ]
    if not valid_tokens:
        return

    messages = []
    for token in valid_tokens:
        is_urgent_alert = 'urgent' in title.lower() or 'overdue' in title.lower() or 'due' in title.lower() or (data and data.get('is_urgent'))
        is_hourly = (data and data.get('type') == 'HOURLY_WORK_REMINDER')
        channel_id = 'urgent-due-alerts-channel' if is_urgent_alert else ('hourly-work-reminders' if is_hourly else 'task-alerts-channel')
        msg = {
            'to': token,
            'sound': 'default',
            'title': title,
            'body': body,
            'priority': 'high',
            'channelId': channel_id,
        }
        if data:
            msg['data'] = data
        messages.append(msg)

    def _do_push():
        try:
            resp = requests.post(
                'https://exp.host/--/api/v2/push/send',
                json=messages,
                headers={
                    'Accept': 'application/json',
                    'Accept-Encoding': 'gzip, deflate',
                    'Content-Type': 'application/json',
                },
                timeout=10
            )
            print(f"[ExpoPush] Sent to {len(messages)} device(s) - HTTP {resp.status_code}")
        except Exception as e:
            print(f"[ExpoPush] Push delivery exception: {e}")

    threading.Thread(target=_do_push, daemon=True).start()


def record_user_login(user, request, platform='web', device_info=''):
    ip = request.META.get('HTTP_X_FORWARDED_FOR', request.META.get('REMOTE_ADDR', ''))
    if ip and ',' in ip:
        ip = ip.split(',')[0].strip()
    user_agent = request.META.get('HTTP_USER_AGENT', '')
    session_key = getattr(request.session, 'session_key', '') or ''
    
    session_log = UserSessionLog.objects.create(
        user=user,
        session_key=session_key,
        platform=platform,
        device_info=device_info,
        ip_address=ip or '',
        user_agent=user_agent or '',
        is_active=True
    )
    return session_log


def record_user_logout(user, request=None):
    if user:
        UserSessionLog.objects.filter(user=user, is_active=True).update(
            is_active=False,
            logout_time=timezone.now()
        )

def dispatch_email_and_notification(recipient, subject, body, event_type, task=None, title=None, push_title=None, push_body=None, push_data=None, html_body=None, force=False):
    """
    Sends email via background thread, records it in DispatchedEmailLog,
    creates an in-app Notification, and dispatches a rich push notification
    containing ALL task details directly to mobile devices.
    Guarantees responsive HTML email template with NextUp and Rathinam logos.

    CRITICAL SUNDAY POLICY: Sunday is an official weekly holiday.
    No emails are dispatched to users on Sunday unless explicitly forced (force=True).
    """
    if not recipient:
        return None

    # Ensure recipient has a valid email address
    if not getattr(recipient, 'email', None) or not recipient.email.strip():
        fallback_email = f"{recipient.username}@tasktracker.enterprise"
        recipient.email = fallback_email
        try:
            recipient.save(update_fields=['email'])
        except Exception:
            pass

    from_email = getattr(settings, 'DEFAULT_FROM_EMAIL', 'notifications@tasktracker.enterprise')

    # Automatically construct branded HTML email if not explicitly provided
    final_html_body = html_body
    if not final_html_body:
        rec_name = (recipient.get_full_name() or recipient.username) if recipient else "Team Member"
        final_html_body = render_plain_body_to_html(
            subject=subject,
            body=body,
            recipient_name=rec_name,
            event_type=event_type,
            task=task
        )

    # Check Sunday weekly holiday rule: Suppress outbound emails to users on Sunday
    is_sunday = is_sunday_holiday()
    should_send_email = force or (not is_sunday)

    # CRITICAL 0-TASK RULE: For scheduled work reminders (9 AM start, 6 PM wrap-up, and routine reminders),
    # strictly block email if user has 0 active tasks!
    if should_send_email and event_type in (
        'HOURLY_WORK_REMINDER', 'DAILY_9AM_REMINDER', 'DAILY_6PM_WRAPUP',
        'WORK_DAY_START', 'WORK_DAY_WRAPUP', 'MORNING_REMINDER', 'EVENING_REMINDER'
    ):
        has_active = Task.objects.filter(
            Q(assigned_to=recipient) | build_co_assign_task_q(recipient.id),
            status__in=[Task.STATUS_TODO, Task.STATUS_IN_PROGRESS, Task.STATUS_CHANGES_REQUESTED]
        ).exists()
        if not has_active:
            print(f"[EmailDispatch] 🛑 Blocked {event_type} to {recipient.email}: user has 0 active tasks (TODO, IN_PROGRESS, or CHANGES_REQUESTED).")
            should_send_email = False

    email_log = None
    if should_send_email:
        # Non-blocking async dispatch: spawns background thread so HTTP worker immediately returns
        threading.Thread(
            target=_async_send_mail,
            args=(subject, body, from_email, recipient.email, final_html_body, force),
            daemon=True
        ).start()

        # Log dispatched email in database for real-time audit & UI demonstration with rich HTML
        email_log = DispatchedEmailLog.objects.create(
            recipient_email=recipient.email,
            recipient_name=recipient.get_full_name() or recipient.username,
            subject=subject,
            body=final_html_body or body,
            event_type=event_type,
        )
    else:
        print(f"[EmailDispatch] 🏖️ Sunday Holiday: Outbound email to {recipient.email} silenced ({event_type}).")

    # Create in-app Notification
    notif_title = title or subject
    notification = Notification.objects.create(
        recipient=recipient,
        title=notif_title,
        message=body,
        notification_type=event_type,
        task=task,
    )

    # Determine rich push notification title and body with ALL task details
    final_push_title = push_title or notif_title

    if push_body:
        final_push_body = push_body
    elif task:
        due_str = str(task.due_date) if task.due_date else "Flexible timeline"
        dept_str = f"{task.department.name} ({task.department.code})" if task.department else "General"
        priority_str = task.get_priority_display()
        status_str = task.get_status_display()
        raw_desc = (task.description or "").strip()
        clean_desc = re.sub(r'<!--.*?-->', '', raw_desc).strip()
        if len(clean_desc) > 180:
            clean_desc = clean_desc[:180] + "..."
        if not clean_desc:
            clean_desc = "No additional instructions provided."

        assigned_by_str = ""
        if hasattr(task, 'created_by') and task.created_by:
            assigned_by_str = f" • By: {task.created_by.get_full_name() or task.created_by.username}"

        final_push_body = (
            f"🎯 Priority: {priority_str} • 📅 Due: {due_str}\n"
            f"🏢 Dept: {dept_str}{assigned_by_str} • 📊 {status_str}\n"
            f"📝 {clean_desc}"
        )
    else:
        final_push_body = body[:240]

    merged_push_data = {
        'taskId': task.id if task else None,
        'type': event_type,
        'notificationId': notification.id,
    }
    if task:
        merged_push_data.update({
            'title': task.title,
            'priority': task.priority,
            'department': task.department.code if task.department else 'General',
            'dueDate': str(task.due_date) if task.due_date else '',
            'status': task.status,
            'description': task.description or '',
            'is_urgent': (task.priority == Task.PRIORITY_URGENT),
        })
    if push_data and isinstance(push_data, dict):
        merged_push_data.update(push_data)

    # Dispatch native mobile push notification to recipient's active devices
    try:
        active_tokens = list(recipient.devices.filter(is_active=True).values_list('device_token', flat=True))
        if active_tokens:
            send_expo_push_notification(
                tokens=active_tokens,
                title=final_push_title,
                body=final_push_body,
                data=merged_push_data
            )
    except Exception as push_err:
        print(f"[ExpoPush] Device lookup error: {push_err}")

    return email_log, notification



def log_activity(user, action, details, department=None, task=None):
    dept = department or (task.department if task else (user.department if user else None))
    return ActivityLog.objects.create(
        user=user,
        action=action,
        details=details,
        department=dept,
        task=task,
    )


# --- Lifecycle Notification Triggers ---

def format_timeline_text(due_date):
    if not due_date:
        return "Flexible timeline (No deadline)"
    today = timezone.now().date()
    diff = (due_date - today).days
    if diff < 0:
        return f"{due_date} (🚨 OVERDUE by {abs(diff)} day{'s' if abs(diff) != 1 else ''})"
    elif diff == 0:
        return f"{due_date} (⚠️ DUE TODAY)"
    elif diff == 1:
        return f"{due_date} (⏰ DUE TOMORROW)"
    else:
        return f"{due_date} (⏰ {diff} days remaining)"


def is_gm_own_task(task):
    if not task:
        return False
    # If explicitly flagged as GM own task
    if getattr(task, 'is_gm_own_task', False):
        # But if assigned to a regular staff member, it is a delegated task to staff, not a private GM task
        if task.assigned_to and getattr(task.assigned_to, 'role', '') not in [User.ROLE_GENERAL_MANAGER, User.ROLE_SUPER_ADMIN]:
            return False
        return True
    if task.assigned_to and getattr(task.assigned_to, 'role', '') in [User.ROLE_GENERAL_MANAGER, User.ROLE_SUPER_ADMIN]:
        # Only GM own task if there are NO co-assigned team members
        if '<!-- CO_ASSIGN_TEAM:' not in (getattr(task, 'description', '') or ''):
            return True
    return False


def build_co_assign_task_q(user_id, field_prefix=''):
    """
    Builds a DB Q filter matching tasks where user_id appears in CO_ASSIGN_TEAM
    or MEETING_DATA JSON metadata inside description, supporting both numeric
    and quoted-string JSON IDs accurately without substring prefix false matches.
    """
    uid = str(user_id).strip()
    desc_field = f"{field_prefix}description__icontains"
    q = Q()
    for key in ('assignedToId', 'staffId'):
        q |= Q(**{desc_field: f'"{key}":"{uid}"'})
        q |= Q(**{desc_field: f'"{key}": "{uid}"'})
        for sep in (',', '}', ' '):
            q |= Q(**{desc_field: f'"{key}":{uid}{sep}'})
            q |= Q(**{desc_field: f'"{key}": {uid}{sep}'})
    meeting_q = (
        Q(**{desc_field: f'"id":"{uid}"'})
        | Q(**{desc_field: f'"id": "{uid}"'})
        | Q(**{desc_field: f'"id":{uid},'})
        | Q(**{desc_field: f'"id": {uid},'})
    )
    q |= (Q(**{f"{field_prefix}description__icontains": '<!-- MEETING_DATA:'}) & meeting_q)
    return q


def build_co_assign_dept_q(dept_id, field_prefix=''):
    """
    Matches tasks where dept_id appears as a co-assigned departmentId in CO_ASSIGN_TEAM.
    """
    did = str(dept_id).strip()
    desc_field = f"{field_prefix}description__icontains"
    q = Q(**{desc_field: f'"departmentId":"{did}"'}) | Q(**{desc_field: f'"departmentId": "{did}"'})
    for sep in (',', '}', ' '):
        q |= Q(**{desc_field: f'"departmentId":{did}{sep}'})
        q |= Q(**{desc_field: f'"departmentId": {did}{sep}'})
    return q


def get_task_target_recipients(task):
    """
    Strict Task Isolation:
    Returns ONLY the directly assigned individual and explicitly co-assigned team members.
    Never broadcasts or shares task alerts with other department members or managers.
    """
    recipients = set()
    if task.assigned_to and task.assigned_to.is_active:
        recipients.add(task.assigned_to)

    import json
    match = re.search(r'<!-- CO_ASSIGN_TEAM:(.*?) -->', task.description or '')
    if match:
        try:
            team_info = json.loads(match.group(1))
            for item in team_info:
                assigned_to_id = item.get('assignedToId') or item.get('staffId')
                if assigned_to_id is not None and str(assigned_to_id).strip() != '':
                    try:
                        co_user = User.objects.filter(id=int(assigned_to_id), is_active=True).first()
                        if co_user:
                            recipients.add(co_user)
                    except (ValueError, TypeError):
                        pass
        except Exception:
            pass
    return recipients


def get_gm_recipients(exclude_user=None):
    """
    Returns active General Manager and Super Admin users to ensure executive management oversight.
    """
    gms = User.objects.filter(role__in=[User.ROLE_GENERAL_MANAGER, User.ROLE_SUPER_ADMIN], is_active=True)
    if exclude_user:
        gms = gms.exclude(id=exclude_user.id)
    return list(gms)


def notify_task_assigned(task, assigned_by):
    # GM Own Task: Never send notification or email to anyone
    if is_gm_own_task(task):
        return

    # If this is a meeting, dispatch the dedicated Meeting Invitation with Google Meet & Google Calendar
    meeting_meta = parse_task_meeting_data(task)
    if meeting_meta.get('is_meeting'):
        notify_meeting_scheduled(task, assigned_by)
        return

    # Strictly notify only the assigned person and explicitly co-assigned team members
    recipients = get_task_target_recipients(task)
    if not recipients and task.assigned_to and task.assigned_to.is_active:
        recipients = {task.assigned_to}

    timeline_str = format_timeline_text(task.due_date)
    subject_prefix = f"[{task.department.code}]" if (task.department and getattr(task.department, 'code', None)) else "[NextUp]"
    if task.due_date:
        subject = f"✉️ {subject_prefix} New Task & Timeline: '{task.title}' (Due: {task.due_date})"
    else:
        subject = f"✉️ {subject_prefix} New Task Assigned: '{task.title}'"

    assigned_by_name = (assigned_by.get_full_name() or assigned_by.username) if assigned_by else "Management"
    due_str = str(task.due_date) if task.due_date else "Flexible timeline"
    dept_str = f"{task.department.name} ({task.department.code})" if task.department else "General"
    priority_str = task.get_priority_display()
    status_str = task.get_status_display()

    # Clean description for mobile push notification
    raw_desc = (task.description or "").strip()
    clean_desc = re.sub(r'<!--.*?-->', '', raw_desc).strip()
    if len(clean_desc) > 200:
        clean_desc = clean_desc[:200] + "..."
    if not clean_desc:
        clean_desc = "No additional instructions provided."

    push_title = f"📋 New Task Assigned: {task.title}"
    if task.priority == Task.PRIORITY_URGENT:
        push_title = f"🚨 [URGENT TASK] {task.title}"

    push_body = (
        f"🎯 Priority: {priority_str} • 📅 Due: {due_str}\n"
        f"🏢 Dept: {dept_str} • 👤 By: {assigned_by_name}\n"
        f"📝 {clean_desc}"
    )

    is_urgent = (task.priority == Task.PRIORITY_URGENT)
    badge_variant = 'urgent' if is_urgent else 'primary'
    badge_text = "🚨 URGENT TASK ASSIGNED" if is_urgent else "📋 NEW TASK ASSIGNMENT"

    for rec in recipients:
        is_assignee = (task.assigned_to and rec.id == task.assigned_to.id)
        role_note = "You have been assigned to" if is_assignee else f"Staff member '{task.assigned_to.get_full_name() if task.assigned_to else 'Unassigned'}' was assigned to"

        body = (
            f"Hello {rec.get_full_name() or rec.username},\n\n"
            f"{role_note} task '{task.title}' by {assigned_by_name}.\n\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📋 TASK TIMELINE & SPECIFICATIONS:\n"
            f"• Department: {dept_str}\n"
            f"• Priority: {priority_str}\n"
            f"• Target Timeline / Due Date: {timeline_str}\n"
            f"• Current Status: {status_str}\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"Description:\n{clean_desc}\n\n"
            f"Please ensure deliverables are planned and tracked according to this timeline on the NextUp portal.\n\n"
            f"Best regards,\nNextUp • Rathinam Group of Institutions"
        )

        details_dict = [
            ("Department", dept_str),
            ("Priority", priority_str),
            ("Target Timeline", timeline_str),
            ("Current Status", status_str),
            ("Assigned By", assigned_by_name),
        ]
        if not is_assignee and task.assigned_to:
            details_dict.insert(3, ("Assigned Staff", task.assigned_to.get_full_name() or task.assigned_to.username))

        html_body = build_branded_html_email(
            title=subject,
            recipient_name=rec.get_full_name() or rec.username,
            badge_text=badge_text,
            badge_variant=badge_variant,
            headline=f"Task Assignment: {task.title}",
            intro_lines=[
                f"{role_note} task <strong>'{html.escape(task.title)}'</strong> by <strong>{html.escape(assigned_by_name)}</strong>."
            ],
            details_dict=details_dict,
            description_text=clean_desc,
            action_url="https://www.rguedu.in/nextup/",
            action_text="View Task in NextUp Portal",
            closing_text="Please ensure deliverables are planned and tracked according to this timeline on the NextUp portal."
        )

        dispatch_email_and_notification(
            recipient=rec,
            subject=subject,
            body=body,
            event_type='TASK_ASSIGNED',
            task=task,
            title=f"Task Assigned: {task.title} (Due: {task.due_date or 'Flexible'})",
            push_title=push_title,
            push_body=push_body,
            html_body=html_body,
        )

    # Also notify GM when new task is created / delegated
    if not is_gm_own_task(task):
        gms = get_gm_recipients(exclude_user=assigned_by)
        for gm in gms:
            if gm in recipients:
                continue
            gm_subject = f"📋 [{dept_str}] New Deliverable Created: '{task.title}'"
            gm_html = build_branded_html_email(
                title=gm_subject,
                recipient_name=gm.get_full_name() or gm.username,
                badge_text="📋 NEW TASK DELEGATED",
                badge_variant="primary",
                headline=f"New Task Delegated: {task.title}",
                intro_lines=[
                    f"A new deliverable <strong>'{html.escape(task.title)}'</strong> was created by <strong>{html.escape(assigned_by_name)}</strong> in department <strong>{html.escape(dept_str)}</strong>.",
                    f"Assigned staff: <strong>{html.escape(task.assigned_to.get_full_name() if task.assigned_to else 'Unassigned')}</strong>."
                ],
                details_dict=[
                    ("Department", dept_str),
                    ("Assigned Staff", task.assigned_to.get_full_name() if task.assigned_to else "Unassigned"),
                    ("Priority", priority_str),
                    ("Target Timeline", timeline_str),
                    ("Delegated By", assigned_by_name),
                ],
                description_text=clean_desc,
                action_url="https://www.rguedu.in/nextup/",
                action_text="View in Management Portal",
                closing_text="This deliverable has been logged in NextUp enterprise task tracker."
            )
            dispatch_email_and_notification(
                recipient=gm,
                subject=gm_subject,
                body=(
                    f"Hello {gm.get_full_name() or gm.username},\n\n"
                    f"New task '{task.title}' in {dept_str} was delegated by {assigned_by_name} to {task.assigned_to.get_full_name() if task.assigned_to else 'Unassigned'}.\n\n"
                    f"Priority: {priority_str} • Due Date: {timeline_str}\n"
                    f"Description:\n{clean_desc}\n\n"
                    f"View in portal: https://www.rguedu.in/nextup/"
                ),
                event_type='TASK_ASSIGNED',
                task=task,
                title=f"New Deliverable Delegated: {task.title}",
                html_body=gm_html,
            )


def notify_task_timeline_updated(task, updated_by, old_due_date):
    if is_gm_own_task(task):
        return

    # Strictly notify only assigned person and explicitly co-assigned team members
    recipients = get_task_target_recipients(task)

    timeline_str = format_timeline_text(task.due_date)
    subject = f"⏰ [{task.department.code if task.department else 'NextUp'}] Timeline Updated: '{task.title}' (New Deadline: {task.due_date or 'None'})"

    for rec in recipients:
        body = (
            f"Hello {rec.get_full_name() or rec.username},\n\n"
            f"The timeline for task '{task.title}' has been updated by {updated_by.get_full_name() or updated_by.username}.\n\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📅 UPDATED TIMELINE:\n"
            f"• Previous Deadline: {old_due_date or 'None'}\n"
            f"• New Target Timeline: {timeline_str}\n"
            f"• Priority: {task.get_priority_display()}\n"
            f"• Department: {task.department.name if task.department else 'General'}\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"Please adjust your schedule and task milestones accordingly on NextUp."
        )
        html_body = build_branded_html_email(
            title=subject,
            recipient_name=rec.get_full_name() or rec.username,
            badge_text="⏰ TIMELINE RESCHEDULED",
            badge_variant="warning",
            headline=f"Timeline Updated: {task.title}",
            intro_lines=[
                f"The target timeline for task <strong>'{html.escape(task.title)}'</strong> has been updated by <strong>{html.escape(updated_by.get_full_name() or updated_by.username)}</strong>."
            ],
            details_dict=[
                ("Task", task.title),
                ("Previous Deadline", str(old_due_date or 'Flexible / None')),
                ("New Target Timeline", timeline_str),
                ("Priority", task.get_priority_display()),
                ("Department", task.department.name if task.department else "General"),
            ],
            action_url="https://www.rguedu.in/nextup/",
            action_text="Review Updated Timeline",
            closing_text="Please adjust your schedule and milestone deliverables accordingly on NextUp."
        )
        dispatch_email_and_notification(
            recipient=rec,
            subject=subject,
            body=body,
            event_type='TIMELINE_UPDATED',
            task=task,
            title=f"Timeline Updated: {task.title} -> {task.due_date or 'Flexible'}",
            html_body=html_body,
        )

    # Also notify GM when timeline is modified
    gms = get_gm_recipients(exclude_user=updated_by)
    for gm in gms:
        if gm in recipients:
            continue
        gm_body = (
            f"Hello {gm.get_full_name() or gm.username},\n\n"
            f"The target timeline for task '{task.title}' was updated by {updated_by.get_full_name() or updated_by.username}.\n"
            f"• Previous Deadline: {old_due_date or 'None'}\n"
            f"• New Target Deadline: {timeline_str}\n"
            f"• Assigned Staff: {task.assigned_to.get_full_name() if task.assigned_to else 'Unassigned'}\n"
            f"• Priority: {task.get_priority_display()}\n"
        )
        gm_html = build_branded_html_email(
            title=subject,
            recipient_name=gm.get_full_name() or gm.username,
            badge_text="⏰ TIMELINE RESCHEDULED",
            badge_variant="warning",
            headline=f"Timeline Rescheduled: {task.title}",
            intro_lines=[
                f"The target timeline for task <strong>'{html.escape(task.title)}'</strong> was rescheduled by <strong>{html.escape(updated_by.get_full_name() or updated_by.username)}</strong>."
            ],
            details_dict=[
                ("Task", task.title),
                ("Assigned Staff", task.assigned_to.get_full_name() if task.assigned_to else "Unassigned"),
                ("Previous Deadline", str(old_due_date or 'Flexible / None')),
                ("New Target Timeline", timeline_str),
                ("Priority", task.get_priority_display()),
                ("Department", task.department.name if task.department else "General"),
            ],
            action_url="https://www.rguedu.in/nextup/",
            action_text="View in Management Portal",
            closing_text="Please review the updated timeline on NextUp."
        )
        dispatch_email_and_notification(
            recipient=gm,
            subject=subject,
            body=gm_body,
            event_type='TIMELINE_UPDATED',
            task=task,
            title=f"Timeline Updated: {task.title} -> {task.due_date or 'Flexible'}",
            html_body=gm_html,
        )


def notify_task_details_updated(task, updated_by, changes_summary="Task specifications updated"):
    """
    Dispatches branded email notification to BOTH User (Assigned Staff) and GM
    whenever task title, description, priority, or specifications are modified.
    """
    if is_gm_own_task(task):
        return

    recipients = set(get_task_target_recipients(task))
    for gm in get_gm_recipients():
        recipients.add(gm)

    if updated_by in recipients:
        recipients.remove(updated_by)

    editor_name = updated_by.get_full_name() or updated_by.username
    subject = f"📝 [{task.department.code if task.department else 'NextUp'}] Task Details Updated: '{task.title}'"
    timeline_str = format_timeline_text(task.due_date)

    for rec in recipients:
        body = (
            f"Hello {rec.get_full_name() or rec.username},\n\n"
            f"Task '{task.title}' was updated by {editor_name}.\n\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📋 LATEST TASK SPECIFICATIONS:\n"
            f"• Title: {task.title}\n"
            f"• Department: {task.department.name if task.department else 'General'}\n"
            f"• Priority: {task.get_priority_display()}\n"
            f"• Status: {task.get_status_display()}\n"
            f"• Target Deadline: {timeline_str}\n"
            f"• Assigned Staff: {task.assigned_to.get_full_name() if task.assigned_to else 'Unassigned'}\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"Update Summary: {changes_summary}\n\n"
            f"Please review the updated deliverable on the NextUp portal."
        )
        html_body = build_branded_html_email(
            title=subject,
            recipient_name=rec.get_full_name() or rec.username,
            badge_text="📝 TASK DETAILS UPDATED",
            badge_variant="primary",
            headline=f"Task Updated: {task.title}",
            intro_lines=[
                f"Task <strong>'{html.escape(task.title)}'</strong> was edited by <strong>{html.escape(editor_name)}</strong>."
            ],
            details_dict=[
                ("Task", task.title),
                ("Department", task.department.name if task.department else "General"),
                ("Priority", task.get_priority_display()),
                ("Status", task.get_status_display()),
                ("Target Due Date", timeline_str),
                ("Assigned Staff", task.assigned_to.get_full_name() if task.assigned_to else "Unassigned"),
                ("Edited By", editor_name),
            ],
            notes_callout=changes_summary,
            action_url="https://www.rguedu.in/nextup/",
            action_text="View Updated Task in NextUp",
            closing_text="Please review the updated deliverable requirements on the NextUp portal."
        )
        dispatch_email_and_notification(
            recipient=rec,
            subject=subject,
            body=body,
            event_type='TASK_UPDATED',
            task=task,
            title=f"Task Updated: {task.title}",
            html_body=html_body,
        )


def notify_timeline_reminder(task, triggered_by=None):
    if is_gm_own_task(task):
        return []

    # Strictly send mail only for tasks in TODO, IN_PROGRESS, or CHANGES_REQUESTED
    if task.status not in [Task.STATUS_TODO, Task.STATUS_IN_PROGRESS, Task.STATUS_CHANGES_REQUESTED]:
        return []

    # Strictly notify only assigned person and explicitly co-assigned team members
    recipients = get_task_target_recipients(task)

    if not recipients:
        return []

    timeline_str = format_timeline_text(task.due_date)
    sender_note = f" sent by {triggered_by.get_full_name() or triggered_by.username}" if triggered_by else " (Automated System Reminder)"

    today = timezone.now().date()
    diff = (task.due_date - today).days if task.due_date else 999
    if diff < 0:
        prefix = "🚨 OVERDUE NOTICE"
        badge_variant = "urgent"
    elif diff == 0:
        prefix = "⚠️ DUE TODAY"
        badge_variant = "warning"
    elif diff <= 2:
        prefix = "⏰ DEADLINE APPROACHING"
        badge_variant = "warning"
    else:
        prefix = "📅 TIMELINE REMINDER"
        badge_variant = "primary"

    subject = f"{prefix}: '{task.title}' [{task.department.code}]"

    logs = []
    for rec in recipients:
        body = (
            f"Hello {rec.get_full_name() or rec.username},\n\n"
            f"This is a milestone timeline reminder{sender_note} regarding task '{task.title}':\n\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"⏰ TIMELINE REMINDER DETAILS:\n"
            f"• Target Deadline: {timeline_str}\n"
            f"• Assigned Staff: {task.assigned_to.get_full_name() if task.assigned_to else 'Unassigned'}\n"
            f"• Priority: {task.get_priority_display()}\n"
            f"• Current Status: {task.get_status_display()}\n"
            f"• Department: {task.department.name} ({task.department.code})\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"Task Description:\n{task.description or 'No additional description provided.'}\n\n"
            f"Please verify progress and submit completed deliverables on the NextUp portal before the deadline."
        )
        html_body = build_branded_html_email(
            title=subject,
            recipient_name=rec.get_full_name() or rec.username,
            badge_text=prefix,
            badge_variant=badge_variant,
            headline=f"{prefix}: {task.title}",
            intro_lines=[
                f"This is an operational milestone timeline reminder{html.escape(sender_note)} regarding task <strong>'{html.escape(task.title)}'</strong>."
            ],
            details_dict=[
                ("Target Deadline", timeline_str),
                ("Assigned Staff", task.assigned_to.get_full_name() if task.assigned_to else "Unassigned"),
                ("Priority", task.get_priority_display()),
                ("Current Status", task.get_status_display()),
                ("Department", f"{task.department.name} ({task.department.code})" if task.department else "General"),
            ],
            description_text=(task.description or "").strip(),
            action_url="https://www.rguedu.in/nextup/",
            action_text="Open Task in NextUp",
            closing_text="Please verify progress and submit completed deliverables on the NextUp portal before the deadline."
        )
        res = dispatch_email_and_notification(
            recipient=rec,
            subject=subject,
            body=body,
            event_type='TIMELINE_REMINDER',
            task=task,
            title=f"{prefix}: {task.title}",
            html_body=html_body,
        )
        if res:
            logs.append(res)
    return logs


def check_and_dispatch_all_timeline_reminders(force=False):
    """
    Checks all active non-closed tasks with due dates and dispatches
    timeline reminder emails for tasks that are overdue, due today, or due in <= 2 days.
    Active Schedule: Monday to Saturday. Sunday is a weekly holiday (silenced unless force=True).
    """
    now_ist = get_india_current_time()
    if not force and is_sunday_holiday(now_ist):
        print("[TimelineReminder] 🏖️ Today is Sunday (Weekly Holiday). Automated deadline reminder emails & notifications are paused.")
        return {
            'tasks_checked': 0,
            'emails_dispatched': 0,
            'items': [],
            'holiday_notice': 'Sunday is a weekly holiday. Automated deadline reminder emails and notifications are paused (Monday to Saturday only).'
        }

    today = now_ist.date()
    two_days_out = today + timezone.timedelta(days=2)

    # Strictly check only tasks in TODO, IN_PROGRESS, or CHANGES_REQUESTED
    active_tasks = Task.objects.filter(
        status__in=[Task.STATUS_TODO, Task.STATUS_IN_PROGRESS, Task.STATUS_CHANGES_REQUESTED],
        due_date__isnull=False,
        due_date__lte=two_days_out
    ).select_related('department', 'assigned_to')

    dispatched_count = 0
    items = []
    for task in active_tasks:
        res = notify_timeline_reminder(task)
        if res:
            dispatched_count += len(res)
        items.append({
            'task_id': task.id,
            'title': task.title,
            'timeline_text': format_timeline_text(task.due_date),
            'assignee_email': task.assigned_to.email if task.assigned_to else 'Unassigned',
        })

    return {
        'tasks_checked': active_tasks.count(),
        'emails_dispatched': dispatched_count,
        'items': items,
    }


def notify_submitted_for_gm_verification(task, submitted_by):
    # 1. Alert all General Managers and Super Admins
    gms = User.objects.filter(role__in=[User.ROLE_GENERAL_MANAGER, User.ROLE_SUPER_ADMIN], is_active=True)
    for gm in gms:
        subject = f"✉️ Task Awaiting Verification: {task.title}"
        body = (
            f"Hello {gm.get_full_name() or gm.username},\n\n"
            f"Task '{task.title}' in {task.department.name} has been marked complete by "
            f"{submitted_by.get_full_name() or submitted_by.username} and is awaiting your final verification and closure sign-off.\n\n"
            f"Priority: {task.get_priority_display()}\n"
            f"Assigned Staff: {task.assigned_to.get_full_name() if task.assigned_to else 'Unassigned'}\n\n"
            f"Please log in to the GM Dashboard to review and approve or request changes."
        )
        html_body = build_branded_html_email(
            title=subject,
            recipient_name=gm.get_full_name() or gm.username,
            badge_text="🔍 VERIFICATION & CLOSURE REQUEST",
            badge_variant="purple",
            headline=f"Task Awaiting Verification: {task.title}",
            intro_lines=[
                f"Task <strong>'{html.escape(task.title)}'</strong> in <strong>{html.escape(task.department.name if task.department else 'General')}</strong> has been marked complete by <strong>{html.escape(submitted_by.get_full_name() or submitted_by.username)}</strong> and is awaiting your final verification and closure sign-off."
            ],
            details_dict=[
                ("Task", task.title),
                ("Department", task.department.name if task.department else "General"),
                ("Priority", task.get_priority_display()),
                ("Assigned Staff", task.assigned_to.get_full_name() if task.assigned_to else "Unassigned"),
                ("Submitted By", submitted_by.get_full_name() or submitted_by.username),
            ],
            action_url="https://www.rguedu.in/nextup/approvals",
            action_text="Open GM Verification Hub",
            closing_text="Please log in to the GM Dashboard to review and approve or request changes."
        )
        dispatch_email_and_notification(
            recipient=gm,
            subject=subject,
            body=body,
            event_type='GM_REVIEW_REQUEST',
            task=task,
            title=f"Task Awaiting Verification: {task.title}",
            html_body=html_body,
        )

    # 2. Also send confirmation email to the User / Assigned Staff
    staff_recipients = get_task_target_recipients(task)
    for staff in staff_recipients:
        staff_subject = f"🔍 [Under Review] Deliverable Submitted: '{task.title}'"
        staff_body = (
            f"Hello {staff.get_full_name() or staff.username},\n\n"
            f"Your deliverable for task '{task.title}' was submitted by {submitted_by.get_full_name() or submitted_by.username} "
            f"and is currently under review awaiting GM verification and closure sign-off.\n\n"
            f"Department: {task.department.name if task.department else 'General'}\n"
            f"Priority: {task.get_priority_display()}\n"
            f"Target Timeline: {format_timeline_text(task.due_date)}\n\n"
            f"You will be notified as soon as the General Manager verifies your submission."
        )
        staff_html = build_branded_html_email(
            title=staff_subject,
            recipient_name=staff.get_full_name() or staff.username,
            badge_text="🔍 SUBMITTED FOR GM VERIFICATION",
            badge_variant="purple",
            headline=f"Deliverable In Review: {task.title}",
            intro_lines=[
                f"Your deliverable for task <strong>'{html.escape(task.title)}'</strong> was submitted by <strong>{html.escape(submitted_by.get_full_name() or submitted_by.username)}</strong> and is currently under review by the General Manager."
            ],
            details_dict=[
                ("Task", task.title),
                ("Department", task.department.name if task.department else "General"),
                ("Priority", task.get_priority_display()),
                ("Status", "PENDING GM APPROVAL"),
                ("Target Due Date", format_timeline_text(task.due_date)),
            ],
            action_url="https://www.rguedu.in/nextup/",
            action_text="View Deliverable Status",
            closing_text="You will be notified as soon as the General Manager verifies your submission."
        )
        dispatch_email_and_notification(
            recipient=staff,
            subject=staff_subject,
            body=staff_body,
            event_type='TASK_SUBMITTED_FOR_REVIEW',
            task=task,
            title=f"In Review: {task.title}",
            html_body=staff_html,
        )


def notify_gm_approved(task, gm_user, notes=""):
    # 1. Strictly notify assigned person and explicitly co-assigned team members
    recipients = get_task_target_recipients(task)
    notes_str = f"\nGM Approval Remarks: {notes}\n" if notes else ""

    for rec in recipients:
        subject = f"✉️ Task Verified & Closed: {task.title}"
        body = (
            f"Hello {rec.get_full_name() or rec.username},\n\n"
            f"Great news! Task '{task.title}' has been officially verified and closed by General Manager "
            f"{gm_user.get_full_name() or gm_user.username}.{notes_str}\n"
            f"Status: CLOSED & VERIFIED\n"
            f"Closed Date: {task.closed_at.strftime('%Y-%m-%d %H:%M') if task.closed_at else 'Just now'}\n\n"
            f"Thank you for your hard work!"
        )
        html_body = build_branded_html_email(
            title=subject,
            recipient_name=rec.get_full_name() or rec.username,
            badge_text="✅ TASK VERIFIED & CLOSED",
            badge_variant="success",
            headline=f"Task Verified & Closed: {task.title}",
            intro_lines=[
                f"Great news! Task <strong>'{html.escape(task.title)}'</strong> has been officially verified and closed by General Manager <strong>{html.escape(gm_user.get_full_name() or gm_user.username)}</strong>."
            ],
            details_dict=[
                ("Task", task.title),
                ("Status", "CLOSED & VERIFIED"),
                ("Closed Date", task.closed_at.strftime('%Y-%m-%d %H:%M') if task.closed_at else "Just now"),
                ("Verified By", gm_user.get_full_name() or gm_user.username),
            ],
            notes_callout=notes if notes else None,
            action_url="https://www.rguedu.in/nextup/",
            action_text="View Closed Task",
            closing_text="Thank you for your dedicated hard work and milestone completion!"
        )
        dispatch_email_and_notification(
            recipient=rec,
            subject=subject,
            body=body,
            event_type='GM_APPROVED',
            task=task,
            title=f"Task Verified & Closed: {task.title}",
            html_body=html_body,
        )

    # 2. Also send milestone closure confirmation to GM & Management team
    gms = get_gm_recipients()
    for gm in gms:
        if gm in recipients:
            continue
        gm_subject = f"✅ [Milestone Closed] Task Verified: '{task.title}'"
        gm_body = (
            f"Hello {gm.get_full_name() or gm.username},\n\n"
            f"Task '{task.title}' has been officially verified and closed by {gm_user.get_full_name() or gm_user.username}.{notes_str}\n"
            f"Assigned Staff: {task.assigned_to.get_full_name() if task.assigned_to else 'Unassigned'}\n"
            f"Department: {task.department.name if task.department else 'General'}\n"
            f"Closed Date: {task.closed_at.strftime('%Y-%m-%d %H:%M') if task.closed_at else 'Just now'}\n"
        )
        gm_html = build_branded_html_email(
            title=gm_subject,
            recipient_name=gm.get_full_name() or gm.username,
            badge_text="✅ MILESTONE VERIFIED & CLOSED",
            badge_variant="success",
            headline=f"Task Verified & Closed: {task.title}",
            intro_lines=[
                f"Task <strong>'{html.escape(task.title)}'</strong> completed by <strong>{html.escape(task.assigned_to.get_full_name() if task.assigned_to else 'Staff')}</strong> was officially verified and closed by <strong>{html.escape(gm_user.get_full_name() or gm_user.username)}</strong>."
            ],
            details_dict=[
                ("Task", task.title),
                ("Assigned Staff", task.assigned_to.get_full_name() if task.assigned_to else "Unassigned"),
                ("Department", task.department.name if task.department else "General"),
                ("Status", "CLOSED & VERIFIED"),
                ("Closed Date", task.closed_at.strftime('%Y-%m-%d %H:%M') if task.closed_at else "Just now"),
                ("Verified By", gm_user.get_full_name() or gm_user.username),
            ],
            notes_callout=notes if notes else None,
            action_url="https://www.rguedu.in/nextup/",
            action_text="View Closed Task",
            closing_text="Official verification recorded in NextUp enterprise audit trail."
        )
        dispatch_email_and_notification(
            recipient=gm,
            subject=gm_subject,
            body=gm_body,
            event_type='GM_APPROVED',
            task=task,
            title=f"Task Verified & Closed: {task.title}",
            html_body=gm_html,
        )


def notify_gm_changes_requested(task, gm_user, feedback_notes):
    # 1. Strictly notify assigned person and explicitly co-assigned team members
    recipients = get_task_target_recipients(task)

    for rec in recipients:
        subject = f"✉️ Changes Requested: {task.title}"
        body = (
            f"Hello {rec.get_full_name() or rec.username},\n\n"
            f"General Manager {gm_user.get_full_name() or gm_user.username} reviewed task '{task.title}' "
            f"and requested changes before final closure.\n\n"
            f"GM Feedback Notes:\n\"{feedback_notes}\"\n\n"
            f"Please address the feedback notes and re-submit the task for verification."
        )
        html_body = build_branded_html_email(
            title=subject,
            recipient_name=rec.get_full_name() or rec.username,
            badge_text="⚠️ REVISIONS REQUESTED",
            badge_variant="warning",
            headline=f"Changes Requested: {task.title}",
            intro_lines=[
                f"General Manager <strong>{html.escape(gm_user.get_full_name() or gm_user.username)}</strong> reviewed task <strong>'{html.escape(task.title)}'</strong> and requested changes before final closure."
            ],
            details_dict=[
                ("Task", task.title),
                ("Department", task.department.name if task.department else "General"),
                ("Reviewed By", gm_user.get_full_name() or gm_user.username),
            ],
            notes_callout=feedback_notes,
            action_url="https://www.rguedu.in/nextup/",
            action_text="Open Task & Update Deliverables",
            closing_text="Please address the feedback notes and re-submit the task for verification."
        )
        dispatch_email_and_notification(
            recipient=rec,
            subject=subject,
            body=body,
            event_type='GM_CHANGES_REQUESTED',
            task=task,
            title=f"Changes Requested: {task.title}",
            html_body=html_body,
        )

    # 2. Also send revision copy to GM
    gms = get_gm_recipients()
    for gm in gms:
        if gm in recipients:
            continue
        gm_subject = f"⚠️ [Revision Sent] Changes Requested on '{task.title}'"
        gm_body = (
            f"Hello {gm.get_full_name() or gm.username},\n\n"
            f"Revisions were requested on task '{task.title}' for staff {task.assigned_to.get_full_name() if task.assigned_to else 'Unassigned'}.\n\n"
            f"Feedback: {feedback_notes}\n"
        )
        gm_html = build_branded_html_email(
            title=gm_subject,
            recipient_name=gm.get_full_name() or gm.username,
            badge_text="⚠️ REVISIONS REQUESTED",
            badge_variant="warning",
            headline=f"Changes Requested: {task.title}",
            intro_lines=[
                f"Revisions were requested on task <strong>'{html.escape(task.title)}'</strong> from staff <strong>{html.escape(task.assigned_to.get_full_name() if task.assigned_to else 'Staff')}</strong> by <strong>{html.escape(gm_user.get_full_name() or gm_user.username)}</strong>."
            ],
            details_dict=[
                ("Task", task.title),
                ("Assigned Staff", task.assigned_to.get_full_name() if task.assigned_to else "Unassigned"),
                ("Department", task.department.name if task.department else "General"),
                ("Status", "CHANGES_REQUESTED"),
                ("Reviewed By", gm_user.get_full_name() or gm_user.username),
            ],
            notes_callout=feedback_notes,
            action_url="https://www.rguedu.in/nextup/",
            action_text="View in GM Hub",
            closing_text="The assigned staff member has been notified via branded email with your feedback notes."
        )
        dispatch_email_and_notification(
            recipient=gm,
            subject=gm_subject,
            body=gm_body,
            event_type='GM_CHANGES_REQUESTED',
            task=task,
            title=f"Changes Requested: {task.title}",
            html_body=gm_html,
        )


def notify_staff_created(staff_user, created_by_user):
    subject = f"✉️ Welcome to {staff_user.department.name if staff_user.department else 'the'} Team"
    body = (
        f"Hello {staff_user.get_full_name() or staff_user.username},\n\n"
        f"Your account has been created by {created_by_user.get_full_name() or created_by_user.username}.\n\n"
        f"Username: {staff_user.username}\n"
        f"Department: {staff_user.department.name if staff_user.department else 'Global'}\n"
        f"Role: {staff_user.get_role_display()}\n\n"
        f"You can now access the NextUp portal to manage your assigned tasks."
    )
    html_body = build_branded_html_email(
        title=subject,
        recipient_name=staff_user.get_full_name() or staff_user.username,
        badge_text="👋 WELCOME TO NEXTUP",
        badge_variant="primary",
        headline=f"Welcome to NextUp, {staff_user.get_full_name() or staff_user.username}!",
        intro_lines=[
            f"Your NextUp account has been created by <strong>{html.escape(created_by_user.get_full_name() or created_by_user.username)}</strong>."
        ],
        details_dict=[
            ("Username", staff_user.username),
            ("Department", staff_user.department.name if staff_user.department else "Global"),
            ("Role", staff_user.get_role_display()),
        ],
        action_url="https://www.rguedu.in/nextup/",
        action_text="Log In to NextUp Portal",
        closing_text="You can now access the NextUp portal to manage your assigned tasks and deliverables."
    )
    dispatch_email_and_notification(
        recipient=staff_user,
        subject=subject,
        body=body,
        event_type='STAFF_CREATED',
        task=None,
        title=f"Welcome to {staff_user.department.name if staff_user.department else 'the'} Team",
        html_body=html_body,
    )


def notify_comment_added(comment):
    task = comment.task
    recipients = set()
    if task.assigned_to and task.assigned_to != comment.author:
        recipients.add(task.assigned_to)
    if task.created_by and task.created_by != comment.author:
        recipients.add(task.created_by)

    # 1. Add all co-assigned staff members
    for target in get_task_target_recipients(task):
        if target != comment.author:
            recipients.add(target)

    # 2. Add all General Managers so management is always in the loop on task discussions
    if not is_gm_own_task(task):
        for gm in get_gm_recipients(exclude_user=comment.author):
            recipients.add(gm)

    author_name = comment.author.get_full_name() or comment.author.username
    subject = f"✉️ New Note on {task.title}"

    for rec in recipients:
        body = (
            f"Hello {rec.get_full_name() or rec.username},\n\n"
            f"{author_name} added a comment on '{task.title}':\n\n"
            f"\"{comment.content}\"\n\n"
            f"View task details to reply."
        )
        html_body = build_branded_html_email(
            title=subject,
            recipient_name=rec.get_full_name() or rec.username,
            badge_text="💬 NEW NOTE ADDED",
            badge_variant="primary",
            headline=f"New Note on '{task.title}'",
            intro_lines=[
                f"<strong>{html.escape(author_name)}</strong> added a new note on task <strong>'{html.escape(task.title)}'</strong>:"
            ],
            notes_callout=comment.content,
            details_dict=[
                ("Task", task.title),
                ("Author", author_name),
                ("Department", task.department.name if task.department else "General"),
            ],
            action_url="https://www.rguedu.in/nextup/",
            action_text="Reply to Note on NextUp",
            closing_text="View task details on the NextUp portal to reply."
        )
        dispatch_email_and_notification(
            recipient=rec,
            subject=subject,
            body=body,
            event_type='COMMENT_ADDED',
            task=task,
            title=f"New Note on {task.title}",
            html_body=html_body,
        )


def send_test_email_verification(to_email, sender_user):
    """
    Directly tests email transmission (SMTP or Console) to a specified recipient address.
    """
    subject = "✉️ [NextUp • Rathinam] Live Email System Verification"
    sender_name = (sender_user.get_full_name() or sender_user.username) if sender_user else "System Admin"
    backend_name = str(getattr(settings, 'EMAIL_BACKEND', 'console'))
    now_utc_str = timezone.now().strftime('%Y-%m-%d %H:%M:%S UTC')

    body = (
        f"Hello,\n\n"
        f"This is an automated operational test email from NextUp Enterprise Management Platform (Rathinam Group of Institutions).\n\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"System Status: ONLINE & ACTIVE\n"
        f"Triggered by: {sender_name} ({getattr(sender_user, 'email', 'admin')})\n"
        f"Server Timestamp: {now_utc_str}\n"
        f"Email Backend: {backend_name}\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"If you received this message, your NextUp email dispatch system is fully connected and active!\n\n"
        f"Best regards,\nNextUp • Rathinam Group of Institutions"
    )

    test_html = build_branded_html_email(
        title=subject,
        recipient_name=sender_name,
        badge_text="🟢 SYSTEM ONLINE",
        badge_variant="success",
        headline="Live Email Dispatch System Verification",
        intro_lines=[
            "This is an automated operational test email dispatched from the NextUp Enterprise Management Platform."
        ],
        details_dict=[
            ("System Status", "ONLINE & CONNECTED"),
            ("Triggered By", f"{sender_name} ({getattr(sender_user, 'email', 'admin')})"),
            ("Server Timestamp", f"{now_utc_str}"),
            ("Email Backend", backend_name),
        ],
        action_url="https://www.rguedu.in/nextup/",
        action_text="Open NextUp Portal",
        closing_text="If you received this message, your NextUp email dispatch system is fully configured and active!"
    )

    email_error = None
    try:
        success = send_branded_email(
            subject=subject,
            plain_text=body,
            recipient_email=to_email,
            html_body=test_html,
            force=True,
        )
        if not success:
            email_error = "Email delivery failed. Please verify your Google App Password and SMTP connection."
    except Exception as e:
        email_error = str(e)

    log_body = test_html
    if email_error:
        log_body += f"\n\n<!-- Delivery Error: {email_error} -->"

    email_log = DispatchedEmailLog.objects.create(
        recipient_email=to_email,
        recipient_name=to_email.split('@')[0],
        subject=subject,
        body=log_body,
        event_type='SYSTEM_TEST',
    )

    return {
        'success': email_error is None,
        'error': email_error,
        'email_log_id': email_log.id,
        'recipient': to_email,
        'backend': getattr(settings, 'EMAIL_BACKEND', 'console')
    }


def push_message_to_assigned_staff(task, sender_user, message_text, send_email=True, send_in_app=True, priority_urgent=False):
    """
    Pushes an instant direct message from manager/GM/admin to the assigned staff member of a task.
    - Sends a dedicated notification email to staff.
    - Creates an in-app notification in their tray.
    - Logs in ActivityLog and records on the TaskComment timeline.
    """
    staff = task.assigned_to
    if not staff:
        raise ValueError("This task does not have an assigned staff member.")

    sender_name = sender_user.get_full_name() or sender_user.username
    sender_role = sender_user.get_role_display()
    staff_name = staff.get_full_name() or staff.username

    urgency_prefix = "🚨 [URGENT] " if priority_urgent else "💬 "
    subject = f"{urgency_prefix}Direct Message from {sender_name}: '{task.title}'"

    formatted_time = timezone.now().strftime('%Y-%m-%d %H:%M UTC')
    deadline_str = format_timeline_text(task.due_date)

    email_body = (
        f"Hello {staff_name},\n\n"
        f"You have received a direct message regarding your assigned task on NextUp:\n\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"📌 DELIVERABLE DETAILS:\n"
        f"• Task ID: #{task.id}\n"
        f"• Title: {task.title}\n"
        f"• Department: {task.department.name} ({task.department.code})\n"
        f"• Status: {task.get_status_display()}\n"
        f"• Priority: {task.get_priority_display()}\n"
        f"• Target Timeline: {deadline_str}\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"💬 DIRECT MESSAGE FROM {sender_name.upper()} ({sender_role}):\n"
        f"\"{message_text}\"\n\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
        f"Sent at: {formatted_time}\n\n"
        f"Please view the task in the portal to reply and update your deliverables:\n"
        f"Portal: https://www.rguedu.in/nextup/\n\n"
        f"Best regards,\n"
        f"NextUp • Rathinam Group of Institutions"
    )

    direct_msg_html = build_branded_html_email(
        title=subject,
        recipient_name=staff_name,
        badge_text="🚨 URGENT DIRECT MESSAGE" if priority_urgent else f"💬 MESSAGE FROM {sender_role.upper()}",
        badge_variant="urgent" if priority_urgent else "primary",
        headline=f"Direct Message: '{task.title}'",
        intro_lines=[
            f"You received an instant message from <strong>{html.escape(sender_name)}</strong> ({html.escape(sender_role)}) regarding your deliverable on NextUp."
        ],
        notes_callout=message_text,
        details_dict=[
            ("Task ID", f"#{task.id}"),
            ("Task Title", task.title),
            ("Department", f"{task.department.name} ({task.department.code})" if task.department else "General"),
            ("Status", task.get_status_display()),
            ("Priority", task.get_priority_display()),
            ("Target Timeline", deadline_str),
            ("Sent At", formatted_time),
        ],
        action_url="https://www.rguedu.in/nextup/",
        action_text="Open Task & Respond",
        closing_text="Please open NextUp to reply and record your progress."
    )

    email_log = None
    notification = None

    if send_email:
        email_error = None
        try:
            success = send_branded_email(
                subject=subject,
                plain_text=email_body,
                recipient_email=staff.email,
                html_body=direct_msg_html,
            )
            if not success:
                email_error = "Direct message email delivery failed."
        except Exception as e:
            email_error = str(e)
            print(f"⚠️ Email dispatch error: {e}")

        email_log = DispatchedEmailLog.objects.create(
            recipient_email=staff.email,
            recipient_name=staff_name,
            subject=subject,
            body=direct_msg_html if not email_error else email_body,
            event_type='DIRECT_STAFF_MESSAGE',
        )

    if send_in_app:
        notification = Notification.objects.create(
            recipient=staff,
            title=f"{urgency_prefix}Direct Message from {sender_name}",
            message=f"Task #{task.id} '{task.title}': {message_text}",
            notification_type='DIRECT_STAFF_MESSAGE',
            task=task,
        )

    # Record in Task Comments so it's transparent on the deliverable thread
    urgent_tag = " [URGENT ALERT]" if priority_urgent else ""
    TaskComment.objects.create(
        task=task,
        author=sender_user,
        content=f"💬 [DIRECT MESSAGE PUSHED TO {staff_name}]{urgent_tag}:\n\"{message_text}\""
    )

    # Also notify GM when direct message is pushed to staff (unless sender is already the GM)
    if not is_gm_own_task(task):
        for gm in get_gm_recipients(exclude_user=sender_user):
            if gm == staff:
                continue
            gm_subject = f"💬 [Copy] Direct Message on '{task.title}' to {staff_name}"
            gm_html = build_branded_html_email(
                title=gm_subject,
                recipient_name=gm.get_full_name() or gm.username,
                badge_text="💬 STAFF DIRECT MESSAGE COPY",
                badge_variant="purple",
                headline=f"Message to {staff_name}: '{task.title}'",
                intro_lines=[
                    f"A direct message was sent to <strong>{html.escape(staff_name)}</strong> by <strong>{html.escape(sender_name)}</strong> ({html.escape(sender_role)}) regarding task <strong>'{html.escape(task.title)}'</strong>."
                ],
                notes_callout=message_text,
                details_dict=[
                    ("Task ID", f"#{task.id}"),
                    ("Task Title", task.title),
                    ("Assigned Staff", staff_name),
                    ("Department", f"{task.department.name} ({task.department.code})" if task.department else "General"),
                    ("Sent By", f"{sender_name} ({sender_role})"),
                    ("Sent At", formatted_time),
                ],
                action_url="https://www.rguedu.in/nextup/",
                action_text="View in Management Portal",
                closing_text="Recorded on NextUp deliverable communication thread."
            )
            try:
                send_branded_email(
                    subject=gm_subject,
                    plain_text=email_body,
                    recipient_email=gm.email,
                    html_body=gm_html,
                )
            except Exception as e:
                print(f"⚠️ Warning sending direct message copy to GM {gm}: {e}")

    # Dispatch mobile push notification to staff devices
    try:
        staff_tokens = list(staff.devices.filter(is_active=True).values_list('device_token', flat=True))
        if staff_tokens:
            send_expo_push_notification(
                tokens=staff_tokens,
                title=f"{urgency_prefix}Direct Message from {sender_name}",
                body=f"Task #{task.id} '{task.title}': {message_text}",
                data={
                    'taskId': task.id,
                    'type': 'DIRECT_STAFF_MESSAGE',
                    'is_urgent': priority_urgent,
                }
            )
    except Exception as staff_push_err:
        print(f"[ExpoPush] Staff message push error: {staff_push_err}")

    # Activity log
    log_activity(
        user=sender_user,
        action="PUSHED_MESSAGE_TO_STAFF",
        details=f"Pushed direct message to {staff_name} on task '{task.title}': '{message_text[:80]}...'",
        department=task.department,
        task=task
    )

    return {
        'staff_id': staff.id,
        'staff_name': staff_name,
        'staff_email': staff.email,
        'email_sent': send_email,
        'in_app_sent': send_in_app,
        'is_urgent': priority_urgent,
        'notification_id': notification.id if notification else None,
        'email_log_id': email_log.id if email_log else None,
        'timestamp': formatted_time,
    }


def dispatch_morning_9am_work_email(user=None, force=False):
    """
    Dispatches the official Morning 9:00 AM Work Day Kick-Off email & notification
    to staff with active deliverables (status: TODO, IN_PROGRESS, CHANGES_REQUESTED).
    Operating Window: Monday to Saturday at 9:00 AM IST.
    Sunday Holiday: Strictly silenced.
    Zero-Task Rule: Strictly skips any staff member with 0 active tasks (NO emails).
    """
    now_ist = get_india_current_time()

    if not force and is_sunday_holiday(now_ist):
        print(f"[Morning9AM] 🏖️ Sunday Holiday: Morning briefings are silenced.")
        return 0

    if user:
        recipients = [user]
    else:
        recipients = list(User.objects.filter(is_active=True))

    today = now_ist.date()
    day_name = now_ist.strftime('%A')
    count = 0

    ACTIVE_STAFF_TASK_STATUSES = [Task.STATUS_TODO, Task.STATUS_IN_PROGRESS, Task.STATUS_CHANGES_REQUESTED]

    for r in recipients:
        try:
            active_tasks = Task.objects.filter(
                Q(assigned_to=r) | build_co_assign_task_q(r.id),
                status__in=ACTIVE_STAFF_TASK_STATUSES
            ).order_by('due_date', '-priority')

            active_count = active_tasks.count()
            # STRICT 0-TASK RULE: Never send if user has 0 active tasks!
            if active_count <= 0:
                print(f"[Morning9AM] Staff {r.username} has 0 active tasks. Skipping morning email.")
                continue

            urgent_or_due = active_tasks.filter(
                Q(priority=Task.PRIORITY_URGENT) | Q(due_date__lte=today)
            )
            urgent_count = urgent_or_due.count()

            top_task = active_tasks.first()
            task_titles = [f"• #{t.id} {t.title} [{t.get_priority_display()} • Due: {t.due_date or 'Flexible'}]" for t in active_tasks[:5]]
            tasks_list_str = "\n".join(task_titles)
            if active_count > 5:
                tasks_list_str += f"\n...and {active_count - 5} more active task(s)."

            subject = f"☀️ [9:00 AM Work Day Start] Today's Deliverables ({active_count} Active • {day_name})"

            body = (
                f"Hello {r.get_full_name() or r.username},\n\n"
                f"Good morning! Your work day begins at 9:00 AM IST ({day_name} • Monday to Saturday Schedule).\n\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"📋 YOUR ACTIVE TASKS FOR TODAY ({active_count} Total):\n"
                f"{tasks_list_str}\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                f"Please review and start on your priority deliverables on the NextUp portal.\n\n"
                f"Best regards,\nNextUp • Rathinam Group of Institutions"
            )

            details_dict = [
                ("Start Time", "9:00 AM IST"),
                ("Day", day_name),
                ("Active Deliverables", f"{active_count} task(s) in progress"),
                ("Urgent / Due Deliverables", f"{urgent_count} urgent deliverable(s)" if urgent_count > 0 else "Normal priority"),
                ("Top Deliverable", f"#{top_task.id} {top_task.title}" if top_task else "None"),
                ("Working Schedule", "Monday – Saturday • 9:00 AM – 6:00 PM IST (Sunday Holiday)"),
            ]

            html_body = build_branded_html_email(
                title=subject,
                recipient_name=r.get_full_name() or r.username,
                badge_text="☀️ 9:00 AM WORK DAY START",
                badge_variant="primary" if urgent_count == 0 else "urgent",
                headline=f"Your Work Day Kick-Off (9:00 AM IST)",
                intro_lines=[
                    f"Good morning! Your work day begins at <strong>9:00 AM IST</strong> ({day_name}).",
                    f"You have <strong>{active_count} active deliverable(s)</strong> awaiting action today (To Do, In Progress, or Changes Requested)."
                ],
                details_dict=details_dict,
                description_text=f"Active tasks scheduled for today:\n{tasks_list_str}",
                action_url="https://www.rguedu.in/nextup/",
                action_text="Start Today's Tasks in NextUp",
                closing_text="Have a productive work day! Please keep task milestones and progress updated."
            )

            dispatch_email_and_notification(
                recipient=r,
                subject=subject,
                body=body,
                event_type='DAILY_9AM_REMINDER',
                task=top_task,
                title=f"☀️ 9:00 AM Work Day Start ({active_count} Tasks)",
                push_title=f"☀️ [9:00 AM Start] {active_count} Active Task(s)",
                push_body=f"Good morning! You have {active_count} active task(s) to work on today. Tap to view your plan.",
                html_body=html_body,
            )
            count += 1
        except Exception as e:
            print(f"[Morning9AM] Error dispatching to {r}: {e}")

    return count


def dispatch_evening_6pm_work_email(user=None, force=False):
    """
    Dispatches the official Evening 6:00 PM Work Day Wrap-Up email & notification
    to staff with active deliverables (status: TODO, IN_PROGRESS, CHANGES_REQUESTED).
    Operating Window: Monday to Saturday at 6:00 PM IST.
    Sunday Holiday: Strictly silenced.
    Zero-Task Rule: Strictly skips any staff member with 0 active tasks (NO emails).
    """
    now_ist = get_india_current_time()

    if not force and is_sunday_holiday(now_ist):
        print(f"[Evening6PM] 🏖️ Sunday Holiday: Evening wrap-ups are silenced.")
        return 0

    if user:
        recipients = [user]
    else:
        recipients = list(User.objects.filter(is_active=True))

    today = now_ist.date()
    day_name = now_ist.strftime('%A')
    count = 0

    ACTIVE_STAFF_TASK_STATUSES = [Task.STATUS_TODO, Task.STATUS_IN_PROGRESS, Task.STATUS_CHANGES_REQUESTED]

    for r in recipients:
        try:
            active_tasks = Task.objects.filter(
                Q(assigned_to=r) | build_co_assign_task_q(r.id),
                status__in=ACTIVE_STAFF_TASK_STATUSES
            ).order_by('due_date', '-priority')

            active_count = active_tasks.count()
            # STRICT 0-TASK RULE: Never send if user has 0 active tasks!
            if active_count <= 0:
                print(f"[Evening6PM] Staff {r.username} has 0 active tasks. Skipping 6:00 PM email.")
                continue

            top_task = active_tasks.first()
            task_titles = [f"• #{t.id} {t.title} [{t.get_status_display()} • Due: {t.due_date or 'Flexible'}]" for t in active_tasks[:5]]
            tasks_list_str = "\n".join(task_titles)
            if active_count > 5:
                tasks_list_str += f"\n...and {active_count - 5} more pending task(s)."

            subject = f"🏁 [6:00 PM End of Day Wrap-Up] Daily Task Summary ({active_count} In Progress • {day_name})"

            body = (
                f"Hello {r.get_full_name() or r.username},\n\n"
                f"The work day is concluding (6:00 PM IST • {day_name}).\n\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
                f"📋 END-OF-DAY STATUS SUMMARY ({active_count} Remaining):\n"
                f"{tasks_list_str}\n"
                f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
                f"Please ensure your daily work updates, deliverable submissions, and progress notes are saved on NextUp before concluding.\n\n"
                f"Best regards,\nNextUp • Rathinam Group of Institutions"
            )

            details_dict = [
                ("Wrap-Up Time", "6:00 PM IST"),
                ("Day", day_name),
                ("Pending Deliverables", f"{active_count} task(s) remaining in progress"),
                ("Working Schedule", "Monday – Saturday • 9:00 AM – 6:00 PM IST (Sunday Holiday)"),
            ]

            html_body = build_branded_html_email(
                title=subject,
                recipient_name=r.get_full_name() or r.username,
                badge_text="🏁 6:00 PM END OF DAY WRAP-UP",
                badge_variant="purple",
                headline="End of Day Wrap-Up (6:00 PM IST)",
                intro_lines=[
                    f"The work day concludes at <strong>6:00 PM IST</strong> ({day_name}).",
                    f"You have <strong>{active_count} pending deliverable(s)</strong> remaining in progress."
                ],
                details_dict=details_dict,
                description_text=f"Remaining tasks in progress:\n{tasks_list_str}",
                action_url="https://www.rguedu.in/nextup/",
                action_text="Review & Update in NextUp",
                closing_text="Work hours complete for today. Please ensure all progress notes and deliverables are recorded."
            )

            dispatch_email_and_notification(
                recipient=r,
                subject=subject,
                body=body,
                event_type='DAILY_6PM_WRAPUP',
                task=top_task,
                title=f"🏁 6:00 PM End of Day Wrap-Up ({active_count} Tasks)",
                push_title=f"🏁 [6:00 PM Wrap-Up] {active_count} Pending Task(s)",
                push_body=f"Work day complete (6:00 PM IST). Please review and submit your progress updates on NextUp.",
                html_body=html_body,
            )
            count += 1
        except Exception as e:
            print(f"[Evening6PM] Error dispatching to {r}: {e}")

    return count


def dispatch_hourly_work_reminders(user=None, enforce_work_hours=False, force=False):
    """
    Legacy dispatcher updated to respect the institutional policy:
    1-hour recurring reminders are REMOVED.
    Automated emails strictly fire twice per working day:
      - 9:00 AM IST: Morning Work Start Briefing
      - 6:00 PM IST: End of Day Wrap-Up
    Between 10:00 AM and 5:00 PM, routine hourly emails are completely suppressed.
    """
    now_ist = get_india_current_time()
    if not force and is_sunday_holiday(now_ist):
        return 0

    current_hour = now_ist.hour
    if current_hour == 9 or (force and current_hour < 14):
        return dispatch_morning_9am_work_email(user=user, force=force)
    elif current_hour == 18 or (force and current_hour >= 14):
        return dispatch_evening_6pm_work_email(user=user, force=force)
    else:
        print(f"[WorkSchedule] 1-hour reminders are disabled. Routine emails only fire at 9:00 AM and 6:00 PM IST. Hour {current_hour}:00 skipped.")
        return 0


def dispatch_daily_9am_work_reminders(user=None, force=False):
    """Backward-compatible alias for dispatch_morning_9am_work_email"""
    return dispatch_morning_9am_work_email(user=user, force=force)


def dispatch_urgent_and_due_date_reminders(user=None, force=False):
    """
    Specifically scans and dispatches push notifications and emails for tasks
    that are marked as URGENT priority, or have a due date of TODAY or are OVERDUE.
    Active Schedule: Monday to Saturday. Sunday is a weekly holiday (silenced unless force=True).
    """
    now_ist = get_india_current_time()
    if not force and is_sunday_holiday(now_ist):
        print("[UrgentReminder] 🏖️ Today is Sunday (Weekly Holiday). Urgent reminder notifications and emails are paused.")
        return {
            'count': 0,
            'tasks': [],
            'holiday_notice': 'Sunday is a weekly holiday. Urgent reminder notifications and emails are paused (Monday to Saturday only).'
        }

    today = now_ist.date()
    tomorrow = today + timezone.timedelta(days=1)

    tasks_qs = Task.objects.filter(
        status__in=[Task.STATUS_TODO, Task.STATUS_IN_PROGRESS, Task.STATUS_CHANGES_REQUESTED]
    ).filter(
        Q(priority=Task.PRIORITY_URGENT) |
        Q(due_date__isnull=False, due_date__lte=tomorrow)
    ).select_related('assigned_to', 'department', 'created_by')

    if user:
        tasks_qs = tasks_qs.filter(Q(assigned_to=user) | build_co_assign_task_q(user.id))

    dispatched = 0
    items = []

    for task in tasks_qs:
        target_users = [user] if user else sorted(get_task_target_recipients(task), key=lambda u: u.id)
        if not target_users:
            continue

        if task.due_date and task.due_date < today:
            diff = (today - task.due_date).days
            headline = f"🚨 [OVERDUE BY {diff}D] '{task.title}'"
            urgency = "OVERDUE"
        elif task.due_date and task.due_date == today:
            headline = f"⚠️ [DUE TODAY] '{task.title}'"
            urgency = "DUE_TODAY"
        else:
            headline = f"🚨 [URGENT DELIVERABLE] '{task.title}'"
            urgency = "URGENT"

        dept_display = f"{task.department.name} ({task.department.code})" if task.department else "General"
        dept_code_str = task.department.code if task.department else "NextUp"

        for assignee in target_users:
            body = (
                f"Hello {assignee.get_full_name() or assignee.username},\n\n"
                f"⚠️ URGENT TASK REMINDER:\n"
                f"• Deliverable: #{task.id} {task.title}\n"
                f"• Department: {dept_display}\n"
                f"• Priority: {task.get_priority_display()}\n"
                f"• Target Deadline: {task.due_date or 'Immediate'}\n"
                f"• Status: {task.get_status_display()}\n\n"
                f"Please prioritize this task and submit your deliverables before 6:00 PM."
            )

            html_body = build_branded_html_email(
                title=f"{headline} [{dept_code_str}]",
                recipient_name=assignee.get_full_name() or assignee.username,
                badge_text=f"🚨 {urgency.replace('_', ' ')}",
                badge_variant="urgent",
                headline=f"Urgent Deliverable: {task.title}",
                intro_lines=[
                    f"⚠️ Urgent deliverable reminder for task <strong>'{html.escape(task.title)}'</strong>."
                ],
                details_dict=[
                    ("Deliverable", f"#{task.id} {task.title}"),
                    ("Department", dept_display),
                    ("Priority", task.get_priority_display()),
                    ("Target Deadline", str(task.due_date) if task.due_date else "Immediate"),
                    ("Status", task.get_status_display()),
                ],
                description_text=(task.description or "").strip(),
                action_url="https://www.rguedu.in/nextup/",
                action_text="Open Deliverable in NextUp",
                closing_text="Please prioritize this task and submit your deliverables before 6:00 PM."
            )

            try:
                dispatch_email_and_notification(
                    recipient=assignee,
                    subject=f"{headline} [{dept_code_str}]",
                    body=body,
                    event_type='URGENT_TASK_REMINDER',
                    task=task,
                    title=headline,
                    html_body=html_body,
                )
                dispatched += 1
                items.append({
                    'task_id': task.id,
                    'title': task.title,
                    'urgency': urgency,
                    'due_date': str(task.due_date) if task.due_date else None,
                    'assigned_to': assignee.username,
                })
            except Exception as e:
                print(f"[UrgentReminder] Error dispatching to {assignee}: {e}")

    return {
        'count': dispatched,
        'tasks': items,
    }


# ==============================================================================
# GOOGLE CALENDAR & MEETING INTEGRATION SERVICES
# ==============================================================================

def parse_task_meeting_data(task_or_desc):
    """
    Parses meeting metadata embedded in task description or checks [MEETING] tag.
    Returns a dict with meeting attributes:
      - is_meeting: bool
      - meeting_time: str (ISO)
      - meeting_end_time: str (ISO)
      - meeting_link: str (Google Meet / Zoom URL)
      - location: str
      - attendees: list of { id, name, email }
    """
    desc = ""
    title = ""
    if hasattr(task_or_desc, 'description'):
        desc = task_or_desc.description or ""
        title = task_or_desc.title or ""
    elif isinstance(task_or_desc, str):
        desc = task_or_desc
    elif isinstance(task_or_desc, dict):
        desc = task_or_desc.get('description', '')
        title = task_or_desc.get('title', '')

    data = {
        'is_meeting': False,
        'meeting_time': '',
        'meeting_end_time': '',
        'meeting_link': '',
        'location': 'Google Meet',
        'attendees': [],
    }

    match = re.search(r'<!-- MEETING_DATA:(.*?) -->', desc)
    if match and match.group(1):
        try:
            parsed = json.loads(match.group(1))
            if isinstance(parsed, dict):
                data['is_meeting'] = True
                data['meeting_time'] = parsed.get('meetingTime') or parsed.get('meeting_time') or ''
                data['meeting_end_time'] = parsed.get('meetingEndTime') or parsed.get('meeting_end_time') or ''
                data['meeting_link'] = parsed.get('meetingLink') or parsed.get('meeting_link') or ''
                data['location'] = parsed.get('location') or 'Google Meet'
                data['attendees'] = parsed.get('attendees') or []
        except Exception:
            pass

    if not data['is_meeting'] and ('[MEETING]' in title.upper() or 'MEETING:' in title.upper()):
        data['is_meeting'] = True

    return data


def build_google_calendar_url(title, start_iso, end_iso=None, description="", location="", attendees=None):
    """
    Constructs a one-click Google Calendar Event URL with pre-filled details,
    dates, Google Meet link location, and attendee invites.
    """
    import urllib.parse
    from datetime import datetime, timedelta

    # Standard clean title
    clean_title = re.sub(r'\[MEETING\]\s*', '', title, flags=re.I).strip()
    event_title = f"Meeting: {clean_title}" if clean_title else "Scheduled Meeting"

    def _to_cal_dt(val):
        if not val:
            return None
        val_str = str(val).strip().replace('Z', '')
        for fmt in ('%Y-%m-%dT%H:%M:%S', '%Y-%m-%d %H:%M:%S', '%Y-%m-%dT%H:%M', '%Y-%m-%d %H:%M', '%Y-%m-%d'):
            try:
                return datetime.strptime(val_str[:19], fmt)
            except Exception:
                continue
        return None

    start_dt = _to_cal_dt(start_iso)
    if not start_dt:
        start_dt = datetime.now() + timedelta(hours=1)

    end_dt = _to_cal_dt(end_iso)
    if not end_dt or end_dt <= start_dt:
        end_dt = start_dt + timedelta(minutes=45)

    dates_str = f"{start_dt.strftime('%Y%m%dT%H%M%S')}/{end_dt.strftime('%Y%m%dT%H%M%S')}"

    clean_desc = re.sub(r'<!--.*?-->', '', description or '').strip()
    details_text = f"{clean_desc}\n\nManaged via NextUp • Rathinam Group: https://www.rguedu.in/nextup/"

    params = {
        'action': 'TEMPLATE',
        'text': event_title,
        'dates': dates_str,
        'details': details_text,
        'location': location or 'Google Meet',
    }

    if attendees:
        clean_emails = [a.strip() for a in attendees if a and '@' in a]
        if clean_emails:
            params['add'] = ','.join(clean_emails)

    return f"https://calendar.google.com/calendar/render?{urllib.parse.urlencode(params)}"


def notify_meeting_scheduled(task, organizer=None, force=True):
    """
    Sends meeting invitation emails and in-app notifications with Google Meet link
    and one-click "Add to Google Calendar" button to all meeting attendees.
    """
    meeting_data = parse_task_meeting_data(task)
    recipients = get_task_target_recipients(task)
    if not recipients and task.assigned_to and task.assigned_to.is_active:
        recipients = {task.assigned_to}

    if not recipients:
        return 0

    organizer_name = (organizer.get_full_name() or organizer.username) if organizer else "Management"
    clean_title = re.sub(r'\[MEETING\]\s*', '', task.title, flags=re.I).strip()
    subject = f"📅 Meeting Invitation: {clean_title}"

    raw_desc = (task.description or "").strip()
    clean_desc = re.sub(r'<!--.*?-->', '', raw_desc).strip()
    if not clean_desc:
        clean_desc = "Agenda and meeting items will be discussed as scheduled."

    time_display = meeting_data.get('meeting_time') or (str(task.due_date) if task.due_date else "As Scheduled")
    location_display = meeting_data.get('location') or 'Google Meet'
    meet_link = meeting_data.get('meeting_link') or ''

    attendee_emails = [r.email for r in recipients if r.email and '@' in r.email]
    gcal_url = build_google_calendar_url(
        title=task.title,
        start_iso=meeting_data.get('meeting_time') or str(task.due_date or ''),
        end_iso=meeting_data.get('meeting_end_time'),
        description=clean_desc,
        location=meet_link or location_display,
        attendees=attendee_emails
    )

    dispatched = 0
    for rec in recipients:
        rec_name = rec.get_full_name() or rec.username

        body = (
            f"Hello {rec_name},\n\n"
            f"You are invited to the upcoming meeting: '{clean_title}' organized by {organizer_name}.\n\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📅 MEETING DETAILS:\n"
            f"• Title: {clean_title}\n"
            f"• Date & Time: {time_display}\n"
            f"• Location / Video: {location_display}\n"
            f"{f'• Google Meet URL: {meet_link}' if meet_link else ''}\n"
            f"• Organizer: {organizer_name}\n"
            f"━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"Agenda:\n{clean_desc}\n\n"
            f"🗓️ Add to Google Calendar: {gcal_url}\n"
            f"{f'📹 Join Google Meet: {meet_link}' if meet_link else ''}\n\n"
            f"Best regards,\nNextUp • Rathinam Group of Institutions"
        )

        details_dict = [
            ("Meeting Title", clean_title),
            ("Date & Time", time_display),
            ("Location / Video", location_display),
            ("Organizer", organizer_name),
        ]
        if meet_link:
            details_dict.append(("Google Meet", meet_link))

        html_body = build_branded_html_email(
            title=subject,
            recipient_name=rec_name,
            badge_text="📅 MEETING INVITATION",
            badge_variant="primary",
            headline=f"Meeting: {clean_title}",
            intro_lines=[
                f"You are invited to attend <strong>'{html.escape(clean_title)}'</strong> organized by <strong>{html.escape(organizer_name)}</strong>."
            ],
            details_dict=details_dict,
            description_text=clean_desc,
            action_url=meet_link if meet_link else gcal_url,
            action_text="Join Google Meet" if meet_link else "Add to Google Calendar",
            closing_text=f'<p style="margin-top:14px;"><a href="{gcal_url}" target="_blank" style="display:inline-block;padding:9px 18px;background:#4f46e5;color:#ffffff;text-decoration:none;border-radius:8px;font-weight:700;font-size:12.5px;">🗓️ Add to Google Calendar</a></p>'
        )

        try:
            dispatch_email_and_notification(
                recipient=rec,
                subject=subject,
                body=body,
                event_type='MEETING_INVITATION',
                task=task,
                title=f"📅 Meeting Invitation: {clean_title}",
                html_body=html_body,
                force=True  # Direct meeting invitations are always sent
            )
            dispatched += 1
        except Exception as e:
            print(f"[MeetingNotice] Error sending invitation to {rec}: {e}")

    return dispatched


def notify_meeting_reminder(task, sender=None, force=True):
    """
    Sends an immediate meeting reminder alert (Email + In-App Push) to all attendees.
    """
    meeting_data = parse_task_meeting_data(task)
    recipients = get_task_target_recipients(task)
    if not recipients and task.assigned_to and task.assigned_to.is_active:
        recipients = {task.assigned_to}

    if not recipients:
        return 0

    clean_title = re.sub(r'\[MEETING\]\s*', '', task.title, flags=re.I).strip()
    subject = f"⏰ Reminder: Meeting '{clean_title}' Starting Soon"
    sender_name = (sender.get_full_name() or sender.username) if sender else "Management"

    time_display = meeting_data.get('meeting_time') or (str(task.due_date) if task.due_date else "Today")
    location_display = meeting_data.get('location') or 'Google Meet'
    meet_link = meeting_data.get('meeting_link') or ''

    attendee_emails = [r.email for r in recipients if r.email and '@' in r.email]
    gcal_url = build_google_calendar_url(
        title=task.title,
        start_iso=meeting_data.get('meeting_time') or str(task.due_date or ''),
        end_iso=meeting_data.get('meeting_end_time'),
        description=(task.description or '').strip(),
        location=meet_link or location_display,
        attendees=attendee_emails
    )

    dispatched = 0
    for rec in recipients:
        rec_name = rec.get_full_name() or rec.username
        body = (
            f"Hello {rec_name},\n\n"
            f"This is a reminder that meeting '{clean_title}' is scheduled for {time_display}.\n\n"
            f"📍 Location / Mode: {location_display}\n"
            f"{f'📹 Google Meet Link: {meet_link}' if meet_link else ''}\n\n"
            f"Please be ready to join on time.\n\n"
            f"Best regards,\nNextUp • Rathinam Group of Institutions"
        )

        details_dict = [
            ("Meeting", clean_title),
            ("Time", time_display),
            ("Location", location_display),
        ]
        if meet_link:
            details_dict.append(("Google Meet", meet_link))

        html_body = build_branded_html_email(
            title=subject,
            recipient_name=rec_name,
            badge_text="⏰ MEETING REMINDER",
            badge_variant="warning",
            headline=f"Starting Soon: {clean_title}",
            intro_lines=[
                f"Reminder from <strong>{html.escape(sender_name)}</strong>: Your scheduled meeting is starting soon."
            ],
            details_dict=details_dict,
            description_text=(task.description or '').strip()[:300],
            action_url=meet_link if meet_link else "https://www.rguedu.in/nextup/",
            action_text="Join Google Meet Now" if meet_link else "Open NextUp Portal",
            closing_text=f'<p style="margin-top:14px;"><a href="{gcal_url}" target="_blank" style="display:inline-block;padding:9px 18px;background:#4f46e5;color:#ffffff;text-decoration:none;border-radius:8px;font-weight:700;font-size:12.5px;">🗓️ Open in Google Calendar</a></p>'
        )

        try:
            dispatch_email_and_notification(
                recipient=rec,
                subject=subject,
                body=body,
                event_type='MEETING_REMINDER',
                task=task,
                title=f"⏰ Meeting Reminder: {clean_title}",
                html_body=html_body,
                force=True
            )
            dispatched += 1
        except Exception as e:
            print(f"[MeetingReminder] Error sending reminder to {rec}: {e}")

    return dispatched


def replace_user_in_task_metadata(description, old_user, new_user, dest_dept=None):
    """
    Replaces old_user with new_user inside CO_ASSIGN_TEAM and MEETING_DATA JSON
    blocks (and updates the readable Co-Assigned bullet block cleanly without losing
    notes, GM_DIRECTIVE, or meeting metadata). Returns (new_description, changed).
    """
    if not description:
        return description, False

    import json
    updated_desc = description
    changed = False
    old_id_str = str(old_user.id)
    new_name = new_user.get_full_name() or new_user.username
    new_email = new_user.email or ''
    target_dept_obj = dest_dept if dest_dept is not None else getattr(new_user, 'department', None)

    # 1. Update CO_ASSIGN_TEAM block
    co_match = re.search(r'<!-- CO_ASSIGN_TEAM:(.*?) -->', updated_desc, flags=re.DOTALL)
    if co_match and co_match.group(1):
        try:
            team_info = json.loads(co_match.group(1))
            if isinstance(team_info, list):
                new_team = []
                seen_ids = set()
                local_changed = False

                for item in team_info:
                    if not isinstance(item, dict):
                        continue
                    item_uid = item.get('assignedToId')
                    if item_uid is None or str(item_uid).strip() == '':
                        item_uid = item.get('staffId')
                    uid_str = str(item_uid).strip() if item_uid is not None else ''

                    if uid_str == old_id_str:
                        local_changed = True
                        if str(new_user.id) in seen_ids:
                            continue
                        seen_ids.add(str(new_user.id))
                        d_obj = target_dept_obj
                        new_entry = {
                            'index': len(new_team) + 1,
                            'deptName': d_obj.name if d_obj else (item.get('deptName') or ''),
                            'deptCode': d_obj.code if d_obj else (item.get('deptCode') or ''),
                            'departmentId': d_obj.id if d_obj else item.get('departmentId'),
                            'staffName': new_name,
                            'staffEmail': new_email,
                            'staffId': new_user.id,
                            'assignedToId': new_user.id,
                        }
                        new_team.append(new_entry)
                    else:
                        if uid_str:
                            if uid_str in seen_ids:
                                continue
                            seen_ids.add(uid_str)
                        item_copy = dict(item)
                        item_copy['index'] = len(new_team) + 1
                        new_team.append(item_copy)

                if local_changed:
                    changed = True
                    team_bullets = []
                    for m in new_team:
                        d_label = m.get('deptName') or ''
                        d_code = m.get('deptCode') or ''
                        dept_str = f"{d_label}{' - ' + d_code if d_code and d_code not in d_label else ''}".strip()
                        s_name = m.get('staffName') or 'Unassigned'
                        s_mail = m.get('staffEmail') or ''
                        team_bullets.append(
                            f"• [{dept_str or 'Dept'}] : {s_name}{f' ({s_mail})' if s_mail else ''}"
                        )
                    metadata_json = json.dumps(new_team)
                    replacement_block = (
                        "📋 Co-Assigned Departments & Staff Members:\n"
                        + "\n".join(team_bullets)
                        + f"\n<!-- CO_ASSIGN_TEAM:{metadata_json} -->"
                    )
                    updated_desc = re.sub(
                        r'(?:📋 Co-Assigned Departments & Staff Members:\r?\n(?:• [^\n]*\r?\n)*)?<!-- CO_ASSIGN_TEAM:.*?-->',
                        lambda _m: replacement_block,
                        updated_desc,
                        count=1,
                        flags=re.DOTALL,
                    )
        except Exception as e:
            print(f"[Handover] Failed updating CO_ASSIGN_TEAM JSON: {e}")

    # 2. Update MEETING_DATA attendees block
    meet_match = re.search(r'<!-- MEETING_DATA:(.*?) -->', updated_desc, flags=re.DOTALL)
    if meet_match and meet_match.group(1):
        try:
            meet_data = json.loads(meet_match.group(1))
            attendees = meet_data.get('attendees') if isinstance(meet_data, dict) else None
            if isinstance(attendees, list):
                new_attendees = []
                seen_att = set()
                meet_changed = False
                for att in attendees:
                    if not isinstance(att, dict):
                        continue
                    aid = str(att.get('id')).strip() if att.get('id') is not None else ''
                    if aid == old_id_str:
                        meet_changed = True
                        if str(new_user.id) in seen_att:
                            continue
                        seen_att.add(str(new_user.id))
                        d_obj = target_dept_obj
                        new_attendees.append({
                            'id': new_user.id,
                            'name': new_name,
                            'email': new_email,
                            'deptName': d_obj.name if d_obj else (att.get('deptName') or ''),
                        })
                    else:
                        if aid:
                            if aid in seen_att:
                                continue
                            seen_att.add(aid)
                        new_attendees.append(att)

                if meet_changed:
                    changed = True
                    meet_data['attendees'] = new_attendees
                    meet_json = json.dumps(meet_data)
                    updated_desc = re.sub(
                        r'<!-- MEETING_DATA:.*?-->',
                        lambda _m: f"<!-- MEETING_DATA:{meet_json} -->",
                        updated_desc,
                        count=1,
                        flags=re.DOTALL,
                    )
        except Exception as e:
            print(f"[Handover] Failed updating MEETING_DATA JSON: {e}")

    return updated_desc, changed


