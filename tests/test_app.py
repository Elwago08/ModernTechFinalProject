from io import BytesIO
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from app import _process_game_image, create_app, db
from app.models import Game, LibraryEntry, Rating, RatingCriterion, User
from werkzeug.security import check_password_hash
from werkzeug.datastructures import FileStorage


class AppTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        database_path = Path(self.temp_dir.name) / "test.db"
        self.app = create_app(
            {
                "TESTING": True,
                "WTF_CSRF_ENABLED": False,
                "SQLALCHEMY_DATABASE_URI": f"sqlite:///{database_path.as_posix()}",
            }
        )
        self.client = self.app.test_client()
        result = self.app.test_cli_runner().invoke(args=["init-db"])
        self.assertEqual(result.exit_code, 0, result.output)
        response = self.client.post(
            "/register",
            data={
                "username": "alice",
                "email": "alice@example.com",
                "password": "a-strong-password-123",
            },
        )
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            self.user_id = User.query.filter_by(username="alice").one().id

    def tearDown(self):
        with self.app.app_context():
            db.session.remove()
            db.drop_all()
            db.engine.dispose()
        self.temp_dir.cleanup()

    @staticmethod
    def png_upload(size=(512, 256)):
        image_data = BytesIO()
        Image.new("RGB", size, color=(30, 80, 120)).save(image_data, format="PNG")
        image_data.seek(0)
        return image_data

    def test_homepage_loads(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)

        self.assertIn(b"My Library", response.data)
        self.assertIn(b"Add a game", response.data)
        self.assertIn(b"No games yet", response.data)

    def test_registration_creates_account_with_hashed_password_and_signs_in(self):
        with self.app.app_context():
            user = db.session.get(User, self.user_id)
            self.assertNotEqual(user.password_hash, "a-strong-password-123")
            self.assertTrue(
                check_password_hash(user.password_hash, "a-strong-password-123")
            )

        response = self.client.get("/")
        self.assertIn(b"alice", response.data)

    def test_auth_forms_include_csrf_tokens(self):
        registration_page = self.app.test_client().get("/register")
        login_page = self.app.test_client().get("/login")

        self.assertIn(b'name="csrf_token"', registration_page.data)
        self.assertIn(b'name="csrf_token"', login_page.data)

    def test_registration_rejects_duplicate_username_and_email_case_insensitively(self):
        duplicate_username = self.app.test_client()
        response = duplicate_username.post(
            "/register",
            data={
                "username": "ALICE",
                "email": "another@example.com",
                "password": "another-strong-password",
            },
        )
        self.assertEqual(response.headers["Location"], "/register")

        duplicate_email = self.app.test_client()
        response = duplicate_email.post(
            "/register",
            data={
                "username": "another",
                "email": "ALICE@EXAMPLE.COM",
                "password": "another-strong-password",
            },
        )
        self.assertEqual(response.headers["Location"], "/register")
        with self.app.app_context():
            self.assertEqual(User.query.count(), 1)

    def test_registration_rejects_invalid_username_email_and_short_password(self):
        cases = (
            {
                "username": "x",
                "email": "valid@example.com",
                "password": "a-strong-password",
            },
            {
                "username": "valid_user",
                "email": "invalid-email",
                "password": "a-strong-password",
            },
            {
                "username": "valid_user",
                "email": "valid@example.com",
                "password": "short",
            },
        )
        for data in cases:
            with self.subTest(data=data):
                client = self.app.test_client()
                response = client.post("/register", data=data)
                self.assertEqual(response.headers["Location"], "/register")

        with self.app.app_context():
            self.assertEqual(User.query.count(), 1)

    def test_login_accepts_email_and_rejects_incorrect_password(self):
        client = self.app.test_client()
        response = client.post(
            "/login",
            data={
                "username": "ALICE@EXAMPLE.COM",
                "password": "a-strong-password-123",
            },
        )
        self.assertEqual(response.headers["Location"], "/")
        self.assertIn(b"alice", client.get("/").data)

        client.post("/logout")
        response = client.post(
            "/login",
            data={"username": "alice", "password": "wrong-password"},
            follow_redirects=True,
        )
        self.assertIn(b"Invalid username/email or password.", response.data)

    def test_login_rejects_external_next_redirect(self):
        for unsafe_next in ("https://example.com", "//example.com", "http://["):
            with self.subTest(next=unsafe_next):
                client = self.app.test_client()
                response = client.post(
                    "/login",
                    query_string={"next": unsafe_next},
                    data={
                        "username": "alice",
                        "password": "a-strong-password-123",
                    },
                )
                self.assertEqual(response.headers["Location"], "/")

    def test_logout_ends_session_and_protected_library_redirects_to_login(self):
        response = self.client.post("/logout")
        self.assertEqual(response.headers["Location"], "/login")

        response = self.client.get("/")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login?next=", response.headers["Location"])
        login_page = self.client.get(response.headers["Location"])
        self.assertEqual(login_page.status_code, 200)
        self.assertIn(b"Log In", login_page.data)
        self.assertIn(b"Register", login_page.data)

    def test_post_routes_reject_requests_without_csrf_token(self):
        self.app.config["WTF_CSRF_ENABLED"] = True
        try:
            response = self.client.post("/library/add", data={"title": "No token"})
        finally:
            self.app.config["WTF_CSRF_ENABLED"] = False

        self.assertEqual(response.status_code, 400)
        with self.app.app_context():
            self.assertEqual(Game.query.count(), 0)

    def test_library_data_is_isolated_between_accounts(self):
        self.client.post("/library/add", data={"title": "Shared Game"})
        with self.app.app_context():
            entry = LibraryEntry.query.one()
            alice_entry_id = entry.id

        bob_client = self.app.test_client()
        bob_client.post(
            "/register",
            data={
                "username": "bob",
                "email": "bob@example.com",
                "password": "another-strong-password-123",
            },
        )
        self.assertNotIn(b"Shared Game", bob_client.get("/").data)

        forbidden_rating = bob_client.get(f"/library/{alice_entry_id}/rating")
        self.assertEqual(forbidden_rating.status_code, 302)
        self.assertEqual(forbidden_rating.headers["Location"], "/")
        bob_client.post(f"/library/{alice_entry_id}/remove")

        with self.app.app_context():
            alice_entry = db.session.get(LibraryEntry, alice_entry_id)
            self.assertIsNotNone(alice_entry)
            self.assertEqual(alice_entry.user.username, "alice")

        self.assertIn(b"Shared Game", self.client.get("/").data)
        bob_client.post(
            "/library/add",
            data={
                "title": "Shared Game",
                "Gameplay": "10",
                "Story": "10",
                "Graphics": "10",
                "Music": "10",
                "Difficulty": "10",
            },
        )
        self.assertIn(b"Overall: 10.0/10", bob_client.get("/").data)
        with self.app.app_context():
            self.assertEqual(Game.query.filter_by(title="Shared Game").count(), 1)
            self.assertEqual(LibraryEntry.query.count(), 2)
            self.assertEqual(Rating.query.count(), 1)
            self.assertEqual(
                LibraryEntry.query.filter_by(user_id=self.user_id).one().rating,
                None,
            )

    def test_homepage_displays_added_games(self):
        self.client.post("/library/add", data={"title": "Example Game"})

        response = self.client.get("/")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"<strong>Example Game</strong>", response.data)
        self.assertNotIn(b'name="title"', response.data)

    def test_library_search_matches_game_name_case_insensitively(self):
        self.client.post("/library/add", data={"title": "The Example Game"})
        self.client.post("/library/add", data={"title": "Another Title"})

        response = self.client.get("/?q=eXaMpLe")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"<strong>The Example Game</strong>", response.data)
        self.assertNotIn(b"<strong>Another Title</strong>", response.data)
        self.assertIn(b'value="eXaMpLe"', response.data)
        self.assertIn(b"Clear", response.data)

    def test_library_search_shows_empty_result_message(self):
        self.client.post("/library/add", data={"title": "Example Game"})

        response = self.client.get("/?q=Missing")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"No games found matching", response.data)
        self.assertIn(b"Missing", response.data)
        self.assertNotIn(b"<strong>Example Game</strong>", response.data)

    def test_blank_library_search_shows_all_games(self):
        self.client.post("/library/add", data={"title": "Example Game"})
        self.client.post("/library/add", data={"title": "Another Title"})

        response = self.client.get("/?q=%20%20")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"<strong>Example Game</strong>", response.data)
        self.assertIn(b"<strong>Another Title</strong>", response.data)

    def test_add_game_page_displays_game_form(self):
        response = self.client.get("/library/add")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'name="title"', response.data)
        self.assertIn(b'name="image"', response.data)
        self.assertIn(b'enctype="multipart/form-data"', response.data)
        self.assertIn(b"data-image-preview-input", response.data)
        self.assertIn(b"data-image-preview", response.data)
        self.assertIn(b"image-preview.js", response.data)
        self.assertIn(b"Back to library", response.data)
        for category in ("Gameplay", "Story", "Graphics", "Music", "Difficulty"):
            self.assertIn(category.encode(), response.data)
            self.assertIn(f'name="{category}_notes"'.encode(), response.data)
        self.assertIn(b'name="overall_notes"', response.data)

    def test_adding_game_with_picture_shows_resized_library_icon(self):
        response = self.client.post(
            "/library/add",
            data={
                "title": "Illustrated Game",
                "image": (self.png_upload(), "cover.png"),
            },
        )

        self.assertEqual(response.status_code, 302)
        homepage = self.client.get("/")
        self.assertIn(b'class="game-thumbnail"', homepage.data)
        with self.app.app_context():
            entry = LibraryEntry.query.one()
            entry_id = entry.id
            self.assertTrue(entry.image_data.startswith(b"\x89PNG\r\n\x1a\n"))

        image_response = self.client.get(f"/library/{entry_id}/image")
        self.assertEqual(image_response.status_code, 200)
        self.assertEqual(image_response.mimetype, "image/png")
        with Image.open(BytesIO(image_response.data)) as image:
            self.assertEqual(image.size, (256, 128))

    def test_invalid_picture_upload_is_rejected(self):
        response = self.client.post(
            "/library/add",
            data={
                "title": "Invalid Picture Game",
                "image": (BytesIO(b"not an image"), "cover.png"),
            },
        )

        self.assertEqual(response.headers["Location"], "/library/add")
        add_page = self.client.get(response.headers["Location"])
        self.assertIn(b"Upload a valid image file", add_page.data)
        with self.app.app_context():
            self.assertEqual(Game.query.count(), 0)
            self.assertEqual(LibraryEntry.query.count(), 0)

    def test_picture_larger_than_three_megabytes_is_rejected(self):
        upload = FileStorage(
            stream=BytesIO(b"x" * (3 * 1024 * 1024 + 1)),
            filename="large.png",
        )

        with self.assertRaisesRegex(ValueError, "3 MB or smaller"):
            _process_game_image(upload)

    def test_uploaded_picture_is_private_to_its_library_account(self):
        self.client.post(
            "/library/add",
            data={
                "title": "Private Cover Game",
                "image": (self.png_upload(), "cover.png"),
            },
        )
        with self.app.app_context():
            entry_id = LibraryEntry.query.one().id

        bob_client = self.app.test_client()
        bob_client.post(
            "/register",
            data={
                "username": "bob",
                "email": "bob@example.com",
                "password": "another-strong-password-123",
            },
        )

        self.assertEqual(
            bob_client.get(f"/library/{entry_id}/image").status_code, 404
        )
        self.assertEqual(
            self.client.get(f"/library/{entry_id}/image").status_code, 200
        )

    def test_adding_game_with_scores_saves_rating_and_average(self):
        response = self.client.post(
            "/library/add",
            data={
                "title": "Rated Game",
                "Gameplay": "8",
                "Story": "9",
                "Graphics": "7",
                "Music": "10",
                "Difficulty": "7",
            },
        )

        self.assertEqual(response.status_code, 302)
        homepage = self.client.get(response.headers["Location"])
        self.assertIn(
            b"Added Rated Game and saved its ratings and notes.", homepage.data
        )
        self.assertIn(b"Overall: 8.2/10", homepage.data)
        with self.app.app_context():
            self.assertEqual(LibraryEntry.query.count(), 1)
            self.assertEqual(Rating.query.count(), 1)
            rating = Rating.query.one()
            self.assertEqual(rating.overall_score, 8.2)
            self.assertEqual(RatingCriterion.query.count(), 5)

    def test_adding_game_with_no_scores_leaves_it_unrated(self):
        response = self.client.post(
            "/library/add",
            data={
                "title": "Unrated Game",
                "Gameplay": "",
                "Story": "",
                "Graphics": "",
                "Music": "",
                "Difficulty": "",
            },
        )

        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            self.assertEqual(LibraryEntry.query.count(), 1)
            self.assertEqual(Rating.query.count(), 0)

    def test_adding_game_saves_optional_category_and_overall_notes(self):
        response = self.client.post(
            "/library/add",
            data={
                "title": "Notes Game",
                "Gameplay": "8",
                "Story": "9",
                "Graphics": "7",
                "Music": "10",
                "Difficulty": "7",
                "Gameplay_notes": "Combat feels responsive.",
                "Music_notes": "The soundtrack is memorable.",
                "overall_notes": "I would replay this.",
            },
        )

        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            rating = Rating.query.one()
            self.assertEqual(rating.notes, "I would replay this.")
            self.assertEqual(
                {criterion.name: criterion.notes for criterion in rating.criteria},
                {
                    "Gameplay": "Combat feels responsive.",
                    "Story": None,
                    "Graphics": None,
                    "Music": "The soundtrack is memorable.",
                    "Difficulty": None,
                },
            )

    def test_adding_game_can_save_notes_without_scores(self):
        response = self.client.post(
            "/library/add",
            data={
                "title": "Notes Only Game",
                "Gameplay_notes": "A note before scoring.",
                "overall_notes": "Try this again later.",
            },
        )

        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            rating = Rating.query.one()
            self.assertIsNone(rating.overall_score)
            self.assertEqual(rating.notes, "Try this again later.")
            self.assertEqual(
                {criterion.name: criterion.notes for criterion in rating.criteria},
                {"Gameplay": "A note before scoring."},
            )

    def test_library_displays_notes_only_rating_as_unrated(self):
        self.client.post(
            "/library/add",
            data={"title": "Notes Only Game", "overall_notes": "Revisit later."},
        )

        response = self.client.get("/")

        self.assertIn(b"Not rated", response.data)
        self.assertIn(b"View rating", response.data)

    def test_adding_game_with_partial_scores_is_rejected(self):
        response = self.client.post(
            "/library/add",
            data={"title": "Partially Rated", "Gameplay": "8"},
        )

        self.assertEqual(response.headers["Location"], "/library/add")
        add_page = self.client.get(response.headers["Location"])
        self.assertIn(b"score all five", add_page.data)
        with self.app.app_context():
            self.assertEqual(Game.query.count(), 0)
            self.assertEqual(LibraryEntry.query.count(), 0)

    def test_adding_game_with_out_of_range_score_is_rejected(self):
        response = self.client.post(
            "/library/add",
            data={
                "title": "Invalidly Rated",
                "Gameplay": "11",
                "Story": "9",
                "Graphics": "7",
                "Music": "10",
                "Difficulty": "7",
            },
        )

        self.assertEqual(response.headers["Location"], "/library/add")
        add_page = self.client.get(response.headers["Location"])
        self.assertIn(b"Scores must be from 1 to 10", add_page.data)
        with self.app.app_context():
            self.assertEqual(Game.query.count(), 0)
            self.assertEqual(LibraryEntry.query.count(), 0)

    def test_library_displays_overall_rating(self):
        self.client.post("/library/add", data={"title": "Example Game"})
        with self.app.app_context():
            entry = LibraryEntry.query.one()
            db.session.add(
                Rating(
                    library_entry=entry,
                    overall_score=8.4,
                    criteria=[
                        RatingCriterion(name="Gameplay", score=8),
                        RatingCriterion(name="Story", score=9),
                        RatingCriterion(name="Graphics", score=8),
                        RatingCriterion(name="Music", score=9),
                        RatingCriterion(name="Difficulty", score=8),
                    ],
                )
            )
            db.session.commit()
            entry_id = entry.id

        response = self.client.get("/")

        self.assertIn(b"Overall: 8.4/10", response.data)
        self.assertIn(b"View rating", response.data)
        self.assertIn(f"/library/{entry_id}/rating".encode(), response.data)

    def test_rating_detail_shows_scores_notes_and_edit_link(self):
        self.client.post(
            "/library/add",
            data={
                "title": "Detailed Game",
                "Gameplay": "8",
                "Story": "9",
                "Graphics": "7",
                "Music": "10",
                "Difficulty": "7",
                "Gameplay_notes": "Responsive combat.",
                "overall_notes": "Worth replaying.",
            },
        )
        with self.app.app_context():
            entry_id = LibraryEntry.query.one().id

        response = self.client.get(f"/library/{entry_id}/rating")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Detailed Game", response.data)
        self.assertIn(b"Overall: 8.2/10", response.data)
        self.assertIn(b"Gameplay", response.data)
        self.assertIn(b"8/10", response.data)
        self.assertIn(b"Responsive combat.", response.data)
        self.assertIn(b"Worth replaying.", response.data)
        self.assertIn(f"/library/{entry_id}/rate".encode(), response.data)

    def test_rating_detail_for_unrated_game_redirects_to_rating_form(self):
        self.client.post("/library/add", data={"title": "Unrated Game"})
        with self.app.app_context():
            entry_id = LibraryEntry.query.one().id

        response = self.client.get(f"/library/{entry_id}/rating")

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], f"/library/{entry_id}/rate")

    def test_rating_form_shows_all_categories(self):
        self.client.post("/library/add", data={"title": "Example Game"})
        with self.app.app_context():
            entry_id = LibraryEntry.query.one().id

        response = self.client.get(f"/library/{entry_id}/rate")

        self.assertEqual(response.status_code, 200)
        for category in ("Gameplay", "Story", "Graphics", "Music", "Difficulty"):
            self.assertIn(category.encode(), response.data)
            self.assertIn(f'name="{category}_notes"'.encode(), response.data)
        self.assertIn(b'name="overall_notes"', response.data)
        self.assertIn(b'name="image"', response.data)
        self.assertIn(b'enctype="multipart/form-data"', response.data)
        self.assertIn(b"data-image-preview-input", response.data)
        self.assertIn(b"data-image-preview", response.data)

    def test_saving_rating_form_adds_picture_to_existing_entry(self):
        self.client.post("/library/add", data={"title": "Example Game"})
        with self.app.app_context():
            entry_id = LibraryEntry.query.one().id

        response = self.client.post(
            f"/library/{entry_id}/rate",
            data={"image": (self.png_upload(), "cover.png")},
        )

        self.assertEqual(response.status_code, 302)
        homepage = self.client.get(response.headers["Location"])
        self.assertIn(
            b"Saved the picture, ratings, and notes for Example Game.",
            homepage.data,
        )
        self.assertIn(b'class="game-thumbnail"', homepage.data)
        with self.app.app_context():
            entry = db.session.get(LibraryEntry, entry_id)
            self.assertTrue(entry.image_data.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertEqual(
            self.client.get(f"/library/{entry_id}/image").status_code, 200
        )

    def test_saving_rating_without_new_picture_preserves_existing_picture(self):
        self.client.post(
            "/library/add",
            data={
                "title": "Example Game",
                "image": (self.png_upload(), "cover.png"),
            },
        )
        with self.app.app_context():
            entry = LibraryEntry.query.one()
            entry_id = entry.id
            original_image = entry.image_data

        self.client.post(
            f"/library/{entry_id}/rate",
            data={category: "8" for category in (
                "Gameplay",
                "Story",
                "Graphics",
                "Music",
                "Difficulty",
            )},
        )

        with self.app.app_context():
            entry = db.session.get(LibraryEntry, entry_id)
            self.assertEqual(entry.image_data, original_image)

    def test_saving_rating_persists_category_scores_and_average(self):
        self.client.post("/library/add", data={"title": "Example Game"})
        with self.app.app_context():
            entry_id = LibraryEntry.query.one().id

        response = self.client.post(
            f"/library/{entry_id}/rate",
            data={
                "Gameplay": "8",
                "Story": "9",
                "Graphics": "7",
                "Music": "10",
                "Difficulty": "7",
            },
        )

        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            rating = Rating.query.one()
            self.assertEqual(rating.overall_score, 8.2)
            self.assertEqual(
                {criterion.name: criterion.score for criterion in rating.criteria},
                {
                    "Gameplay": 8,
                    "Story": 9,
                    "Graphics": 7,
                    "Music": 10,
                    "Difficulty": 7,
                },
            )
        homepage = self.client.get(response.headers["Location"])
        self.assertIn(b"Overall: 8.2/10", homepage.data)

    def test_saving_rating_updates_existing_scores(self):
        self.client.post("/library/add", data={"title": "Example Game"})
        with self.app.app_context():
            entry_id = LibraryEntry.query.one().id

        scores = {
            "Gameplay": "8",
            "Story": "8",
            "Graphics": "8",
            "Music": "8",
            "Difficulty": "8",
        }
        self.client.post(f"/library/{entry_id}/rate", data=scores)
        updated_response = self.client.post(
            f"/library/{entry_id}/rate",
            data={category: "10" for category in scores},
        )

        self.assertEqual(updated_response.status_code, 302)
        with self.app.app_context():
            self.assertEqual(Rating.query.count(), 1)
            self.assertEqual(RatingCriterion.query.count(), 5)
            self.assertEqual(Rating.query.one().overall_score, 10.0)

    def test_saving_rating_updates_and_displays_notes(self):
        self.client.post("/library/add", data={"title": "Example Game"})
        with self.app.app_context():
            entry_id = LibraryEntry.query.one().id
        scores = {
            "Gameplay": "8",
            "Story": "8",
            "Graphics": "8",
            "Music": "8",
            "Difficulty": "8",
        }

        response = self.client.post(
            f"/library/{entry_id}/rate",
            data={
                **scores,
                "Gameplay_notes": "Strong combat.",
                "overall_notes": "A solid experience.",
            },
        )
        self.assertEqual(response.status_code, 302)

        edit_page = self.client.get(f"/library/{entry_id}/rate")

        self.assertIn(b"Strong combat.", edit_page.data)
        self.assertIn(b"A solid experience.", edit_page.data)
        with self.app.app_context():
            rating = Rating.query.one()
            self.assertEqual(rating.notes, "A solid experience.")
            self.assertEqual(
                RatingCriterion.query.filter_by(name="Gameplay").one().notes,
                "Strong combat.",
            )

    def test_clearing_all_rating_scores_and_notes_removes_rating(self):
        self.client.post(
            "/library/add",
            data={
                "title": "Example Game",
                "Gameplay": "8",
                "Story": "8",
                "Graphics": "8",
                "Music": "8",
                "Difficulty": "8",
                "overall_notes": "Good game.",
            },
        )
        with self.app.app_context():
            entry_id = LibraryEntry.query.one().id

        response = self.client.post(
            f"/library/{entry_id}/rate",
            data={
                "Gameplay": "",
                "Story": "",
                "Graphics": "",
                "Music": "",
                "Difficulty": "",
                "overall_notes": "",
            },
        )

        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            self.assertEqual(Rating.query.count(), 0)
            self.assertEqual(RatingCriterion.query.count(), 0)
        homepage = self.client.get(response.headers["Location"])
        self.assertIn(b"Not rated", homepage.data)

    def test_invalid_category_score_is_rejected(self):
        self.client.post("/library/add", data={"title": "Example Game"})
        with self.app.app_context():
            entry_id = LibraryEntry.query.one().id

        response = self.client.post(
            f"/library/{entry_id}/rate",
            data={
                "Gameplay": "11",
                "Story": "9",
                "Graphics": "7",
                "Music": "10",
                "Difficulty": "6",
            },
        )

        self.assertEqual(response.headers["Location"], f"/library/{entry_id}/rate")
        with self.app.app_context():
            self.assertEqual(Rating.query.count(), 0)

    def test_library_url_redirects_to_homepage(self):
        response = self.client.get("/library")

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/")

    def test_adding_game_saves_it_to_signed_in_users_library(self):
        response = self.client.post(
            "/library/add", data={"title": "  Example Game  "}
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/")
        library_page = self.client.get(response.headers["Location"])
        self.assertIn(b"Added Example Game to your library.", library_page.data)
        self.assertIn(b"<strong>Example Game</strong>", library_page.data)

        with self.app.app_context():
            game = Game.query.filter_by(title="Example Game").one()
            entry = LibraryEntry.query.one()
            self.assertEqual(entry.user_id, self.user_id)
            self.assertEqual(entry.game_id, game.id)

    def test_adding_duplicate_game_does_not_duplicate_library_entry(self):
        self.client.post("/library/add", data={"title": "Example Game"})
        response = self.client.post(
            "/library/add", data={"title": "  example game "}
        )

        homepage = self.client.get(response.headers["Location"])
        self.assertIn(b"Example Game is already in your library.", homepage.data)
        with self.app.app_context():
            self.assertEqual(Game.query.count(), 1)
            self.assertEqual(LibraryEntry.query.count(), 1)

    def test_empty_game_name_is_rejected(self):
        response = self.client.post("/library/add", data={"title": "  "})

        self.assertEqual(response.headers["Location"], "/library/add")
        add_page = self.client.get(response.headers["Location"])
        self.assertIn(b"Enter a game name", add_page.data)
        with self.app.app_context():
            self.assertEqual(Game.query.count(), 0)
            self.assertEqual(LibraryEntry.query.count(), 0)

    def test_game_name_over_200_characters_is_rejected(self):
        response = self.client.post("/library/add", data={"title": "G" * 201})

        self.assertEqual(response.headers["Location"], "/library/add")
        add_page = self.client.get(response.headers["Location"])
        self.assertIn(b"200 characters or fewer", add_page.data)
        with self.app.app_context():
            self.assertEqual(Game.query.count(), 0)
            self.assertEqual(LibraryEntry.query.count(), 0)

    def test_removing_game_deletes_library_entry_but_keeps_game(self):
        self.client.post("/library/add", data={"title": "Example Game"})
        with self.app.app_context():
            entry = LibraryEntry.query.one()
            entry_id = entry.id
            db.session.add(Rating(library_entry=entry, overall_score=8))
            db.session.commit()

        response = self.client.post(f"/library/{entry_id}/remove")

        self.assertEqual(response.status_code, 302)
        homepage = self.client.get(response.headers["Location"])
        self.assertIn(b"Removed Example Game from your library.", homepage.data)
        self.assertIn(b"No games yet", homepage.data)
        with self.app.app_context():
            self.assertEqual(LibraryEntry.query.count(), 0)
            self.assertEqual(Rating.query.count(), 0)
            self.assertEqual(Game.query.count(), 1)

    def test_removing_unknown_entry_does_not_delete_games(self):
        self.client.post("/library/add", data={"title": "Example Game"})

        response = self.client.post("/library/999/remove")

        homepage = self.client.get(response.headers["Location"])
        self.assertIn(b"That game is not in your library.", homepage.data)
        self.assertIn(b"Example Game", homepage.data)
        with self.app.app_context():
            self.assertEqual(LibraryEntry.query.count(), 1)
            self.assertEqual(Game.query.count(), 1)

    def test_init_db_creates_foundation_tables(self):
        with self.app.app_context():
            db.session.delete(db.session.get(User, self.user_id))
            db.session.commit()

        result = self.app.test_cli_runner().invoke(args=["init-db"])
        self.assertEqual(result.exit_code, 0, result.output)

        with self.app.app_context():
            self.assertEqual(
                set(db.inspect(db.engine).get_table_names()),
                {"game", "library_entry", "rating", "rating_criterion", "user"},
            )
            self.assertEqual(User.query.count(), 0)

    def test_init_db_adds_image_column_to_existing_library_entry_table(self):
        with self.app.app_context():
            with db.engine.begin() as connection:
                connection.exec_driver_sql(
                    "ALTER TABLE library_entry DROP COLUMN image_data"
                )

        result = self.app.test_cli_runner().invoke(args=["init-db"])

        self.assertEqual(result.exit_code, 0, result.output)
        with self.app.app_context():
            columns = {
                column["name"]
                for column in db.inspect(db.engine).get_columns("library_entry")
            }
            self.assertIn("image_data", columns)

    def test_init_db_upgrades_existing_category_notes_schema(self):
        self.client.post("/library/add", data={"title": "Existing Game"})
        with self.app.app_context():
            entry = LibraryEntry.query.one()
            db.session.add(
                Rating(
                    library_entry=entry,
                    overall_score=8.0,
                    criteria=[RatingCriterion(name="Gameplay", score=8)],
                )
            )
            db.session.commit()
            db.session.remove()

            with db.engine.begin() as connection:
                connection.exec_driver_sql(
                    """
                    CREATE TABLE rating_criterion_legacy (
                        id INTEGER NOT NULL PRIMARY KEY,
                        rating_id INTEGER NOT NULL,
                        name VARCHAR(80) NOT NULL,
                        score INTEGER NOT NULL,
                        CONSTRAINT uq_rating_criterion_name
                            UNIQUE (rating_id, name),
                        CONSTRAINT ck_rating_criterion_score
                            CHECK (score BETWEEN 1 AND 10),
                        FOREIGN KEY(rating_id) REFERENCES rating (id)
                    )
                    """
                )
                connection.exec_driver_sql(
                    "INSERT INTO rating_criterion_legacy "
                    "(id, rating_id, name, score) "
                    "SELECT id, rating_id, name, score FROM rating_criterion"
                )
                connection.exec_driver_sql("DROP TABLE rating_criterion")
                connection.exec_driver_sql(
                    "ALTER TABLE rating_criterion_legacy "
                    "RENAME TO rating_criterion"
                )

        result = self.app.test_cli_runner().invoke(args=["init-db"])

        self.assertEqual(result.exit_code, 0, f"{result.output}\n{result.exception!r}")
        with self.app.app_context():
            columns = {
                column["name"]: column
                for column in db.inspect(db.engine).get_columns("rating_criterion")
            }
            self.assertTrue(columns["score"]["nullable"])
            self.assertTrue(columns["notes"]["nullable"])
            criterion = RatingCriterion.query.one()
            self.assertEqual(criterion.name, "Gameplay")
            self.assertEqual(criterion.score, 8)


if __name__ == "__main__":
    unittest.main()
