# PCBA Workflow App

This app tracks a PCBA job through 3 gated sections:

1. Section 1 tasks are completed by production staff.
2. QA receives an alert when all Section 1 tasks are done.
3. QA approves with a password.
4. Section 2 unlocks only after approval.
5. The same flow repeats for Section 2 and Section 3.

## Files

- `workflow_app.py`: Flask backend and SQLite database logic
- `templates/workflow_dashboard.html`: Web UI
- `static/workflow.css`: Styling
- `static/workflow.js`: Frontend logic

## Local Run

Create a virtual environment if needed, then install Flask:

```bash
pip install -r requirements-workflow.txt
```

Set at least the QA password:

```bash
export QA_APPROVAL_PASSWORD="Ivan@2026"
python workflow_app.py
```

The app runs on port `5001` by default.

## Default Passwords In This Version

- Job creation password: `Cmass@2026`
- QA approval password: `Ivan@2026`

These are the built-in defaults and already work without environment variables.

## Optional Override Environment Variables

- `JOB_CREATION_PASSWORD`: override password for creating jobs
- `QA_APPROVAL_PASSWORD`: override password for approving sections
- `WORKFLOW_DB_PATH`: absolute path to SQLite file (use Render disk path like `/var/data/workflow.db`)

## Optional Email Notification Variables

- `QA_NOTIFICATION_EMAIL`: QA email address (default is `npathan@cmass-ni.com`)
- `EMAIL_FROM`: sender email address
- `SMTP_HOST`: SMTP server hostname
- `SMTP_PORT`: SMTP port, usually `587`
- `SMTP_USERNAME`: SMTP login username
- `SMTP_PASSWORD`: SMTP login password
- `SMTP_USE_TLS`: `true` or `false`
- `APP_BASE_URL`: public URL of your deployed web app to include in email (example: `https://your-app.onrender.com`)

If SMTP variables are missing, the app still works but email alerts are marked as `email-disabled` in the UI.

## Cloud Deployment

### Option 1: Render

1. Push these files to a GitHub repository.
2. Create a new Web Service in Render.
3. Use these settings:

```text
Build command: pip install -r requirements-workflow.txt
Start command: gunicorn workflow_app:app
```

4. Add environment variables in Render:
   - `QA_APPROVAL_PASSWORD`
   - `QA_NOTIFICATION_EMAIL`
   - `EMAIL_FROM`
   - `SMTP_HOST`
   - `SMTP_PORT`
   - `SMTP_USERNAME`
   - `SMTP_PASSWORD`
   - `SMTP_USE_TLS`

### Option 2: Railway

1. Push the project to GitHub.
2. Create a new Railway project from the repo.
3. Add the same environment variables.
4. Railway will run:

```bash
pip install -r requirements-workflow.txt
gunicorn workflow_app:app
```

### Option 3: Small VPS

1. Install Python 3 and Nginx.
2. Install dependencies with `pip install -r requirements-workflow.txt`.
3. Run the app with Gunicorn:

```bash
gunicorn --bind 0.0.0.0:8000 workflow_app:app
```

4. Put Nginx in front of it for HTTPS.

## Important Production Notes

- SQLite is fine for an MVP or small team.
- If many users will update jobs at once, move to PostgreSQL.
- The current version uses a shared approval password. This is simple but not ideal long-term.
- The stronger next step is real user login with roles so only QA accounts can approve.
- Back up `workflow.db` regularly.

## Suggested Next Upgrade

After this MVP is working, add:

1. User login and roles
2. Push notifications to phones
3. File attachments for working data
4. Search and archive for completed jobs
5. Audit export to CSV or PDF