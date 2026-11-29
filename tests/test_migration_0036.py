"""Revision 0036 follows 0035 in one core chain and installs the attachment tables."""
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text

from erpclaw_core.migrate import config, core_head, upgrade

from conftest import drop_everything


def test_revision_0036_follows_0035_in_one_core_chain():
    scripts = ScriptDirectory.from_config(config(plugins=False))
    assert scripts.get_heads() == [core_head()] and "0036" in [r.revision for r in scripts.walk_revisions()]
    assert scripts.get_revision("0036").down_revision == "0035"


def test_revision_0036_installs_upload_attachment_and_widens_the_media_check(engine):
    drop_everything(engine)
    with engine.begin() as conn:
        upgrade(conn, "0035")
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == "0035"
        assert "upload" not in inspect(conn).get_table_names()
        upgrade(conn, "0036")
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == "0036"
        tables = inspect(conn).get_table_names()
        assert "upload" in tables and "attachment" in tables
        upload = {c["name"] for c in inspect(conn).get_columns("upload")}
        assert upload == {"id", "company_id", "person", "name", "media_type", "size", "sha256", "created_at",
                          "expires_at"}
        attachment = {c["name"] for c in inspect(conn).get_columns("attachment")}
        assert attachment == {"id", "company_id", "file_id", "voucher_type", "voucher_id", "name",
                              "copy_to_invoice", "added_by", "created_at", "removed_at", "removed_by",
                              "operation_key"}
        media = conn.execute(text("SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = "
                                   "'ck_file_object_media_type'")).scalar_one()
        assert "image/png" in media and "image/jpeg" in media
        unique = conn.execute(text("SELECT indexdef FROM pg_indexes WHERE indexname = "
                                    "'uq_attachment_document_file'")).scalar_one()
        assert "UNIQUE" in unique and "removed_at IS NULL" in unique
