
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.main import app
from app.core.config import settings
from app.db.session import SessionLocal
from app.models import Invitation, User, UserSession
from app.services.auth import password_hash, token_digest


ORIGIN = "http://127.0.0.1:3000"
PASSWORD = "RINGO-Test-Password-12345!"


def create_user(email, role="owner"):
    with SessionLocal() as db:
        user = User(
            email=email,
            display_name=email.split("@")[0],
            role=role,
            password_hash=password_hash.hash(PASSWORD),
            is_active=True,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        return user.id


def login(client, email):
    response = client.post(
        "/api/auth/login",
        headers={"Origin": ORIGIN},
        json={"email": email, "password": PASSWORD},
    )
    assert response.status_code == 200, response.text
    return response


def csrf_headers(client):
    token = client.cookies.get("ringo_csrf")
    assert token
    return {"X-CSRF-Token": token}


def test_protected_routes_reject_unauthenticated_requests():
    with TestClient(app) as client:
        assert client.get("/api/health").status_code == 200
        assert client.get("/api/campaigns").status_code == 401
        assert client.get("/api/dashboard/summary").status_code == 401
        assert client.get("/api/providers").status_code == 401
        assert client.get("/api/auth/me").status_code == 401


def test_login_creates_session_and_returns_current_user():
    create_user("ahsam-test@example.com")

    with TestClient(app) as client:
        response = login(client, "ahsam-test@example.com")

        assert response.json()["role"] == "owner"
        assert "ringo_session" in client.cookies
        assert "ringo_csrf" in client.cookies

        session_cookie = response.headers.get("set-cookie", "")
        assert "HttpOnly" in session_cookie

        current = client.get("/api/auth/me")
        assert current.status_code == 200
        assert current.json()["email"] == "ahsam-test@example.com"

        assert client.get("/api/campaigns").status_code == 200


def test_production_cookie_domains_are_correct(monkeypatch):
    monkeypatch.setattr(settings, "auth_cookie_domain", ".ringooutbound.com")

    create_user("cookie-domain-test@example.com")

    with TestClient(app) as client:
        response = login(client, "cookie-domain-test@example.com")

        cookies = response.headers.get_list("set-cookie")
        session_cookie = next(c for c in cookies if c.startswith("ringo_session="))
        csrf_cookie = next(c for c in cookies if c.startswith("ringo_csrf="))

        assert "httponly" in session_cookie.lower()
        assert "domain=" not in session_cookie.lower()
        assert "domain=.ringooutbound.com" in csrf_cookie.lower()
        assert "httponly" not in csrf_cookie.lower()

        csrf_token = csrf_cookie.split(";", 1)[0].split("=", 1)[1]

        logout = client.post(
            "/api/auth/logout",
            headers={"X-CSRF-Token": csrf_token},
        )
        assert logout.status_code == 204

        deleted_csrf = next(
            c for c in logout.headers.get_list("set-cookie")
            if c.startswith("ringo_csrf=")
        )
        assert "domain=.ringooutbound.com" in deleted_csrf.lower()


def test_login_rejects_bad_credentials_and_untrusted_origin():
    create_user("owner-login-test@example.com")

    with TestClient(app) as client:
        bad_password = client.post(
            "/api/auth/login",
            headers={"Origin": ORIGIN},
            json={
                "email": "owner-login-test@example.com",
                "password": "incorrect password",
            },
        )
        assert bad_password.status_code == 401

        bad_origin = client.post(
            "/api/auth/login",
            headers={"Origin": "https://attacker.example"},
            json={"email": "owner-login-test@example.com", "password": PASSWORD},
        )
        assert bad_origin.status_code == 403


def test_logout_requires_csrf_and_revokes_session():
    create_user("logout-test@example.com")

    with TestClient(app) as client:
        login(client, "logout-test@example.com")

        missing_csrf = client.post("/api/auth/logout")
        assert missing_csrf.status_code == 403

        logout = client.post(
            "/api/auth/logout",
            headers=csrf_headers(client),
        )
        assert logout.status_code == 204

        assert client.get("/api/auth/me").status_code == 401


def test_owner_can_invite_cofounder_but_cofounder_cannot_invite():
    create_user("owner-invite-test@example.com")

    with TestClient(app) as owner_client:
        login(owner_client, "owner-invite-test@example.com")

        invitation_response = owner_client.post(
            "/api/auth/invitations",
            headers=csrf_headers(owner_client),
            json={
                "email": "cofounder-test@example.com",
                "role": "cofounder",
            },
        )

        assert invitation_response.status_code == 201
        invitation_data = invitation_response.json()
        assert invitation_data["role"] == "cofounder"

        raw_token = invitation_data["token"]

        with SessionLocal() as db:
            stored_invitation = db.scalar(
                select(Invitation).where(
                    Invitation.email == "cofounder-test@example.com"
                )
            )
            assert stored_invitation is not None
            assert stored_invitation.token_hash == token_digest(raw_token)
            assert stored_invitation.token_hash != raw_token

        with TestClient(app) as cofounder_client:
            accepted = cofounder_client.post(
                "/api/auth/invitations/accept",
                headers={"Origin": ORIGIN},
                json={
                    "token": raw_token,
                    "display_name": "Hassan Test",
                    "password": "Hassan-Test-Password-12345!",
                },
            )

            assert accepted.status_code == 200
            assert accepted.json()["role"] == "cofounder"
            assert cofounder_client.get("/api/auth/me").status_code == 200

            forbidden_invite = cofounder_client.post(
                "/api/auth/invitations",
                headers=csrf_headers(cofounder_client),
                json={
                    "email": "unauthorized-test@example.com",
                    "role": "member",
                },
            )
            assert forbidden_invite.status_code == 403

            forbidden_user_list = cofounder_client.get("/api/auth/users")
            assert forbidden_user_list.status_code == 403

            with SessionLocal() as db:
                accepted_invitation = db.scalar(
                    select(Invitation).where(
                        Invitation.token_hash == token_digest(raw_token)
                    )
                )
                assert accepted_invitation.accepted_at is not None

            replay = cofounder_client.post(
                "/api/auth/invitations/accept",
                headers={"Origin": ORIGIN},
                json={
                    "token": raw_token,
                    "display_name": "Another Account",
                    "password": "Another-Test-Password-12345!",
                },
            )
            assert replay.status_code == 400


def test_owner_revocation_invalidates_all_user_sessions():
    owner_id = create_user("owner-revoke-test@example.com")

    with TestClient(app) as owner_client:
        login(owner_client, "owner-revoke-test@example.com")

        invitation = owner_client.post(
            "/api/auth/invitations",
            headers=csrf_headers(owner_client),
            json={
                "email": "revoked-user@example.com",
                "role": "cofounder",
            },
        )
        assert invitation.status_code == 201

        with TestClient(app) as user_client:
            accepted = user_client.post(
                "/api/auth/invitations/accept",
                headers={"Origin": ORIGIN},
                json={
                    "token": invitation.json()["token"],
                    "display_name": "Revoked User",
                    "password": "Revoked-User-Password-12345!",
                },
            )
            assert accepted.status_code == 200

            user_id = accepted.json()["id"]
            assert user_client.get("/api/auth/me").status_code == 200

            revoked = owner_client.delete(
                f"/api/auth/users/{user_id}",
                headers=csrf_headers(owner_client),
            )
            assert revoked.status_code == 204

            assert user_client.get("/api/auth/me").status_code == 401

            with SessionLocal() as db:
                user = db.get(User, user_id)
                assert user.is_active is False

                sessions = db.scalars(
                    select(UserSession).where(
                        UserSession.user_id == user_id
                    )
                ).all()

                assert sessions
                assert all(session.revoked_at is not None for session in sessions)

        # The owner must never be able to revoke their own account.
        forbidden = owner_client.delete(
            f"/api/auth/users/{owner_id}",
            headers=csrf_headers(owner_client),
        )
        assert forbidden.status_code == 403
