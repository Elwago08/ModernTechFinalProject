# Video Game Rating Software

A Flask application for keeping a game library and recording personal ratings.

## Current features

- Register with an individual account and log in/out.
- Keep each user's game library and ratings private to that account.
- Add games to a personal library.
- Optionally upload a game picture to show as a small icon in that user's library.
- Optionally rate a game when adding it, or add/edit its rating later.
- Score Gameplay, Story, Graphics, Music, and Difficulty from 1 to 10.
- Calculate an overall score as the average of the five category scores.
- Add optional notes to each category and an overall note.
- Search the library by a case-insensitive part of a game title.

## Upcoming features

- Password reset and account recovery.
- Further improvements to the game details and rating experience.

## Using the application

Create an account or log in before using the library. Your games and ratings
are associated with your account; another account cannot view or edit them.

1. Select **Register** and create a username, email, and password. Usernames
   must be 3–30 letters, numbers, or underscores; passwords must be at least
   12 characters.
2. Log in using your username or email and password.
3. Open the home page to see your personal library.
4. Select **Add a game** and enter a title. You can optionally select a PNG,
   JPEG, GIF, or WebP picture (up to 3 MB); the app resizes it for your library
   and stores it with your library entry. To add or replace a picture later,
   select **Rate game** or **Edit rating** and choose a new picture. Category
   scores are optional, but
   either leave all five blank or provide a score from 1 to 10 for each.
   Category notes and the overall note are also optional and can be entered
   even when no scores are provided.
5. Use **Search** to find games by title. The search matches part of a title
   and ignores letter case. Use **Clear** to show the full library again.
6. Select **Rate game** for an unrated game to add scores or notes. Select
   **View rating** for a game with saved rating data to see its overall score,
   category scores, and notes. Choose **Edit rating** from that page to make
   changes.
7. Select **Remove** to remove a game from your library. This also
   removes its rating and notes, but leaves the game record in the database.
8. Select **Log out** when you are finished.

## Setup

Requires Python 3.10 or later.

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m flask --app run.py init-db
python run.py
```

Open <http://127.0.0.1:5000>. The SQLite database is stored at
`instance/project.db`. `init-db` can be run again; it creates missing tables
without erasing existing data. Register an account through the app to get
started. The default secret key is for local development only. Set the
`SECRET_KEY` environment variable when deploying. Set
`SESSION_COOKIE_SECURE=true` when serving the app over HTTPS. To run the tests:

```powershell
python -m unittest discover -s tests
```

For databases created by an earlier shared-library version, existing entries
remain associated with their original account and are not automatically
assigned to new users. Back up the database before making any manual transfer.

For databases created by an earlier shared-account version of the app,
`init-db` does not transfer old library entries to newly registered accounts.
Those entries remain associated with their existing database owner and are
not shown in any new user's library. Back up the database before making any
manual data transfer or cleanup.

## Tech stack

- Frontend: HTML and CSS rendered with Flask
- Backend: Python and Flask
- Database: SQLite locally or PostgreSQL on Cloud Run, accessed through
  SQLAlchemy
- Authentication: Flask-Login, Werkzeug password hashing, and Flask-WTF CSRF

## AI Usage
This project was coded almost exclusively using generative AI tools, such as Copilot. All major design descisions and supervision of the entire project was done by me.