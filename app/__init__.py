from io import BytesIO
import os
import re
from urllib.parse import urlsplit

from flask import (
    Flask,
    abort,
    flash,
    redirect,
    render_template,
    request,
    send_file,
    url_for,
)
from flask_login import (
    LoginManager,
    current_user,
    login_required,
    login_user,
    logout_user,
)
from flask_sqlalchemy import SQLAlchemy
from flask_wtf.csrf import CSRFProtect
from PIL import Image, UnidentifiedImageError
from sqlalchemy import func, inspect, or_
from sqlalchemy.exc import IntegrityError
from werkzeug.security import check_password_hash, generate_password_hash

db = SQLAlchemy()
login_manager = LoginManager()
csrf = CSRFProtect()
MAX_GAME_IMAGE_BYTES = 3 * 1024 * 1024
IMAGE_REQUEST_OVERHEAD_BYTES = 64 * 1024


@login_manager.user_loader
def load_user(user_id):
    from app.models import User

    try:
        user_id = int(user_id)
    except (TypeError, ValueError):
        return None
    return db.session.get(User, user_id)


def _upgrade_rating_criterion_notes():
    if db.engine.dialect.name != "sqlite":
        return

    with db.engine.connect() as connection:
        connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
        connection.commit()
        try:
            columns = {
                column["name"]: column
                for column in inspect(connection).get_columns("rating_criterion")
            }
            connection.commit()
            if "notes" in columns and columns["score"]["nullable"]:
                return

            notes_expression = "notes" if "notes" in columns else "NULL"
            with connection.begin():
                connection.exec_driver_sql(
                    """
                    CREATE TABLE rating_criterion_new (
                        id INTEGER NOT NULL PRIMARY KEY,
                        rating_id INTEGER NOT NULL,
                        name VARCHAR(80) NOT NULL,
                        score INTEGER,
                        notes TEXT,
                        CONSTRAINT uq_rating_criterion_name
                            UNIQUE (rating_id, name),
                        CONSTRAINT ck_rating_criterion_score
                            CHECK (score BETWEEN 1 AND 10),
                        FOREIGN KEY(rating_id) REFERENCES rating (id)
                    )
                    """
                )
                connection.exec_driver_sql(
                    "INSERT INTO rating_criterion_new "
                    "(id, rating_id, name, score, notes) "
                    "SELECT id, rating_id, name, score, "
                    f"{notes_expression} FROM rating_criterion"
                )
                connection.exec_driver_sql("DROP TABLE rating_criterion")
                connection.exec_driver_sql(
                    "ALTER TABLE rating_criterion_new RENAME TO rating_criterion"
                )
        finally:
            connection.exec_driver_sql("PRAGMA foreign_keys=ON")
            connection.commit()


def _upgrade_library_entry_image():
    from app.models import LibraryEntry

    columns = {
        column["name"]
        for column in inspect(db.engine).get_columns("library_entry")
    }
    if "image_data" in columns:
        return

    image_type = LibraryEntry.__table__.c.image_data.type.compile(
        dialect=db.engine.dialect
    )
    with db.engine.begin() as connection:
        connection.exec_driver_sql(
            f"ALTER TABLE library_entry ADD COLUMN image_data {image_type}"
        )


def _process_game_image(upload):
    if upload is None or not upload.filename:
        return None

    try:
        upload.stream.seek(0, os.SEEK_END)
        if upload.stream.tell() > MAX_GAME_IMAGE_BYTES:
            raise ValueError("Images must be 3 MB or smaller.")
        upload.stream.seek(0)

        with Image.open(upload.stream) as image:
            if image.format not in {"GIF", "JPEG", "PNG", "WEBP"}:
                raise ValueError("Choose a PNG, JPEG, GIF, or WebP image.")
            if image.width * image.height > 16_000_000:
                raise ValueError("Images must be 16 megapixels or smaller.")

            image.seek(0)
            image.thumbnail((256, 256))
            output = BytesIO()
            image.convert("RGBA").save(output, format="PNG", optimize=True)
            return output.getvalue()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as error:
        raise ValueError("Upload a valid image file.") from error


def create_app(test_config=None):
    app = Flask(__name__, instance_relative_config=True)
    app.config.from_mapping(
        SECRET_KEY=os.environ.get("SECRET_KEY", "development-only-change-me"),
        SQLALCHEMY_DATABASE_URI=os.environ.get(
            "DATABASE_URL", "sqlite:///project.db"
        ),
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get(
            "SESSION_COOKIE_SECURE", ""
        ).lower()
        in {"1", "true"},
        MAX_CONTENT_LENGTH=MAX_GAME_IMAGE_BYTES + IMAGE_REQUEST_OVERHEAD_BYTES,
    )

    if test_config is not None:
        app.config.update(test_config)

    os.makedirs(app.instance_path, exist_ok=True)
    db.init_app(app)
    login_manager.login_view = "login_form"
    login_manager.login_message = "Please log in to access your library."
    login_manager.login_message_category = "info"
    login_manager.session_protection = "strong"
    login_manager.init_app(app)
    csrf.init_app(app)

    from app import models  # noqa: F401

    @app.cli.command("init-db")
    def init_db():
        db.create_all()
        _upgrade_rating_criterion_notes()
        _upgrade_library_entry_image()
        print("Initialized the database. Register an account to get started.")

    @app.get("/register")
    def register_form():
        if current_user.is_authenticated:
            return redirect(url_for("index"))
        return render_template("register.html")

    @app.post("/register")
    def register():
        from app.models import User

        if current_user.is_authenticated:
            return redirect(url_for("index"))

        username = request.form.get("username", "").strip().lower()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        if not re.fullmatch(r"[a-z0-9_]{3,30}", username):
            flash(
                "Usernames must be 3–30 characters using letters, numbers, or underscores.",
                "error",
            )
            return redirect(url_for("register_form"))
        if (
            len(email) > 254
            or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email)
        ):
            flash("Enter a valid email address.", "error")
            return redirect(url_for("register_form"))
        if len(password) < 12:
            flash("Password must be at least 12 characters.", "error")
            return redirect(url_for("register_form"))
        if len(password) > 256:
            flash("Password must be 256 characters or fewer.", "error")
            return redirect(url_for("register_form"))

        if User.query.filter(
            or_(
                func.lower(User.username) == username,
                func.lower(User.email) == email,
            )
        ).first():
            flash("That username or email is already registered.", "error")
            return redirect(url_for("register_form"))

        user = User(
            username=username,
            email=email,
            password_hash=generate_password_hash(password),
        )
        db.session.add(user)
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            flash("That username or email is already registered.", "error")
            return redirect(url_for("register_form"))

        login_user(user)
        flash("Your account has been created.", "success")
        return redirect(url_for("index"))

    @app.get("/login")
    def login_form():
        if current_user.is_authenticated:
            return redirect(url_for("index"))
        return render_template("login.html")

    @app.post("/login")
    def login():
        from app.models import User

        if current_user.is_authenticated:
            return redirect(url_for("index"))

        identifier = request.form.get("username", "").strip().lower()
        password = request.form.get("password", "")
        user = User.query.filter(
            or_(
                func.lower(User.username) == identifier,
                func.lower(User.email) == identifier,
            )
        ).first()
        if user is None or not check_password_hash(user.password_hash, password):
            flash("Invalid username/email or password.", "error")
            return redirect(url_for("login_form"))

        login_user(user)
        next_url = request.args.get("next", "")
        try:
            parsed_next = urlsplit(next_url)
            safe_next = (
                next_url.startswith("/")
                and not next_url.startswith("//")
                and "\\" not in next_url
                and not parsed_next.scheme
                and not parsed_next.netloc
            )
        except ValueError:
            safe_next = False
        if not safe_next:
            next_url = url_for("index")
        return redirect(next_url)

    @app.post("/logout")
    @login_required
    def logout():
        logout_user()
        flash("You have been logged out.", "success")
        return redirect(url_for("login_form"))

    @app.get("/")
    @login_required
    def index():
        from app.models import Game, LibraryEntry

        search_term = request.args.get("q", "").strip()
        library_query = LibraryEntry.query.join(Game).filter(
            LibraryEntry.user_id == current_user.id
        )
        if search_term:
            library_query = library_query.filter(
                func.lower(Game.title).contains(
                    search_term.lower(), autoescape=True
                )
            )
        library_entries = library_query.order_by(LibraryEntry.added_at.desc()).all()
        return render_template(
            "index.html",
            library_entries=library_entries,
            search_term=search_term,
        )

    @app.get("/library")
    @login_required
    def library():
        return redirect(url_for("index"))

    @app.get("/library/<int:entry_id>/rating")
    @login_required
    def view_game_rating(entry_id):
        from app.models import LibraryEntry, RATING_CATEGORIES

        entry = LibraryEntry.query.filter_by(
            id=entry_id, user_id=current_user.id
        ).first()
        if entry is None:
            flash("That game is not in your library.", "error")
            return redirect(url_for("index"))
        if entry.rating is None:
            flash("This game has no rating to view yet.", "info")
            return redirect(url_for("rate_game_form", entry_id=entry.id))

        criteria = {criterion.name: criterion for criterion in entry.rating.criteria}
        return render_template(
            "rating_detail.html",
            entry=entry,
            categories=RATING_CATEGORIES,
            criteria=criteria,
        )

    @app.get("/library/add")
    @login_required
    def add_game_form():
        from app.models import RATING_CATEGORIES

        return render_template("add_game.html", categories=RATING_CATEGORIES)

    @app.get("/library/<int:entry_id>/image")
    @login_required
    def library_entry_image(entry_id):
        from app.models import LibraryEntry

        entry = LibraryEntry.query.filter_by(
            id=entry_id, user_id=current_user.id
        ).first()
        if entry is None or entry.image_data is None:
            abort(404)
        return send_file(BytesIO(entry.image_data), mimetype="image/png")

    @app.post("/library/add")
    @login_required
    def add_game():
        from app.models import (
            Game,
            LibraryEntry,
            Rating,
            RatingCriterion,
            RATING_CATEGORIES,
        )

        title = request.form.get("title", "").strip()
        if not title:
            flash("Enter a game name to add it to your library.", "error")
            return redirect(url_for("add_game_form"))
        if len(title) > 200:
            flash("Game names must be 200 characters or fewer.", "error")
            return redirect(url_for("add_game_form"))

        try:
            image_data = _process_game_image(request.files.get("image"))
        except ValueError as error:
            flash(str(error), "error")
            return redirect(url_for("add_game_form"))

        category_values = {
            category: request.form.get(category, "").strip()
            for category in RATING_CATEGORIES
        }
        category_notes = {
            category: request.form.get(f"{category}_notes", "").strip()
            for category in RATING_CATEGORIES
        }
        overall_notes = request.form.get("overall_notes", "").strip()
        scores = {}
        if any(category_values.values()):
            if not all(category_values.values()):
                flash(
                    "Either leave all rating categories blank or score all five.",
                    "error",
                )
                return redirect(url_for("add_game_form"))

            for category, value in category_values.items():
                try:
                    score = int(value)
                except ValueError:
                    flash(
                        "Enter a whole-number score from 1 to 10 for each category.",
                        "error",
                    )
                    return redirect(url_for("add_game_form"))
                if not 1 <= score <= 10:
                    flash("Scores must be from 1 to 10.", "error")
                    return redirect(url_for("add_game_form"))
                scores[category] = score

        game = Game.query.filter(func.lower(Game.title) == title.lower()).first()
        if game is None:
            game = Game(title=title)
            db.session.add(game)
            db.session.flush()

        existing_entry = LibraryEntry.query.filter_by(
            user_id=current_user.id, game_id=game.id
        ).first()
        if existing_entry is not None:
            if image_data is not None:
                existing_entry.image_data = image_data
                db.session.commit()
                flash(
                    f"{game.title} is already in your library; its picture was updated.",
                    "info",
                )
                return redirect(url_for("index"))
            flash(f"{game.title} is already in your library.", "info")
            return redirect(url_for("index"))

        entry = LibraryEntry(
            user=current_user, game=game, image_data=image_data
        )
        db.session.add(entry)
        if scores or overall_notes or any(category_notes.values()):
            entry.rating = Rating(
                overall_score=(
                    round(sum(scores.values()) / len(RATING_CATEGORIES), 1)
                    if scores
                    else None
                ),
                notes=overall_notes or None,
                criteria=[
                    RatingCriterion(
                        name=category,
                        score=scores.get(category),
                        notes=category_notes[category] or None,
                    )
                    for category in RATING_CATEGORIES
                    if category in scores or category_notes[category]
                ],
            )
        db.session.commit()
        if scores or overall_notes or any(category_notes.values()):
            flash(f"Added {game.title} and saved its ratings and notes.", "success")
        else:
            flash(f"Added {game.title} to your library.", "success")
        return redirect(url_for("index"))

    @app.get("/library/<int:entry_id>/rate")
    @login_required
    def rate_game_form(entry_id):
        from app.models import LibraryEntry, RATING_CATEGORIES

        entry = LibraryEntry.query.filter_by(
            id=entry_id, user_id=current_user.id
        ).first()
        if entry is None:
            flash("That game is not in your library.", "error")
            return redirect(url_for("index"))

        scores = (
            {criterion.name: criterion.score for criterion in entry.rating.criteria}
            if entry.rating
            else {}
        )
        category_notes = (
            {criterion.name: criterion.notes or "" for criterion in entry.rating.criteria}
            if entry.rating
            else {}
        )
        return render_template(
            "rate_game.html",
            entry=entry,
            categories=RATING_CATEGORIES,
            scores=scores,
            category_notes=category_notes,
            overall_notes=entry.rating.notes if entry.rating else "",
        )

    @app.post("/library/<int:entry_id>/rate")
    @login_required
    def save_game_rating(entry_id):
        from app.models import LibraryEntry, Rating, RatingCriterion, RATING_CATEGORIES

        entry = LibraryEntry.query.filter_by(
            id=entry_id, user_id=current_user.id
        ).first()
        if entry is None:
            flash("That game is not in your library.", "error")
            return redirect(url_for("index"))

        try:
            image_data = _process_game_image(request.files.get("image"))
        except ValueError as error:
            flash(str(error), "error")
            return redirect(url_for("rate_game_form", entry_id=entry.id))

        score_values = {
            category: request.form.get(category, "").strip()
            for category in RATING_CATEGORIES
        }
        category_notes = {
            category: request.form.get(f"{category}_notes", "").strip()
            for category in RATING_CATEGORIES
        }
        overall_notes = request.form.get("overall_notes", "").strip()
        scores = {}
        if any(score_values.values()) and not all(score_values.values()):
            flash(
                "Either leave all rating scores blank or score all five categories.",
                "error",
            )
            return redirect(url_for("rate_game_form", entry_id=entry.id))

        for category in RATING_CATEGORIES:
            value = score_values[category]
            if not value:
                continue
            try:
                score = int(value)
            except ValueError:
                flash(
                    "Enter a whole-number score from 1 to 10 for each category.",
                    "error",
                )
                return redirect(url_for("rate_game_form", entry_id=entry.id))
            if not 1 <= score <= 10:
                flash("Scores must be from 1 to 10.", "error")
                return redirect(url_for("rate_game_form", entry_id=entry.id))
            scores[category] = score

        if image_data is not None:
            entry.image_data = image_data

        rating = entry.rating
        if rating is None and (scores or overall_notes or any(category_notes.values())):
            rating = Rating(library_entry=entry)
            db.session.add(rating)

        if rating is not None:
            rating.overall_score = (
                round(sum(scores.values()) / len(RATING_CATEGORIES), 1) if scores else None
            )
            rating.notes = overall_notes or None
            criteria_by_name = {
                criterion.name: criterion for criterion in rating.criteria
            }
            for category in RATING_CATEGORIES:
                score = scores.get(category)
                notes = category_notes[category] or None
                criterion = criteria_by_name.get(category)
                if criterion is None and (score is not None or notes):
                    rating.criteria.append(
                        RatingCriterion(name=category, score=score, notes=notes)
                    )
                elif criterion is not None and (score is not None or notes):
                    criterion.score = score
                    criterion.notes = notes
                elif criterion is not None:
                    rating.criteria.remove(criterion)

            if not scores and not overall_notes and not any(category_notes.values()):
                db.session.delete(rating)

        db.session.commit()
        if image_data is not None:
            flash(
                f"Saved the picture, ratings, and notes for {entry.game.title}.",
                "success",
            )
        else:
            flash(f"Saved ratings and notes for {entry.game.title}.", "success")
        return redirect(url_for("index"))

    @app.post("/library/<int:entry_id>/remove")
    @login_required
    def remove_game(entry_id):
        from app.models import LibraryEntry

        entry = LibraryEntry.query.filter_by(
            id=entry_id, user_id=current_user.id
        ).first()
        if entry is None:
            flash("That game is not in your library.", "error")
            return redirect(url_for("index"))

        title = entry.game.title
        db.session.delete(entry)
        db.session.commit()
        flash(f"Removed {title} from your library.", "success")
        return redirect(url_for("index"))

    return app
