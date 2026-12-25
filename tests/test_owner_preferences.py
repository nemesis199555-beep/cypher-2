"""Tests for owner-controlled, versioned CYPHER preferences."""
import pytest
from backend.app.owner_preferences import OwnerPreferenceStore

def test_preferences_are_owner_scoped_and_versioned(tmp_path):
    store = OwnerPreferenceStore(str(tmp_path / "prefs.db"))
    first = store.update("owner-a", {"response_style": "direct", "autonomy_level": "high"}, expected_revision=0)
    second = store.update("owner-a", {"response_style": "detailed", "learning_goals": ["local model research"]}, expected_revision=1)
    assert first["revision"] == 1 and second["revision"] == 2
    assert store.get("owner-a")["preferences"]["response_style"] == "detailed"
    assert store.get("owner-b")["preferences"] == {}
    assert [item["revision"] for item in store.history("owner-a")] == [2, 1]
    assert store.history("owner-b") == []

def test_restore_creates_new_revision_instead_of_rewriting_history(tmp_path):
    store = OwnerPreferenceStore(str(tmp_path / "prefs.db"))
    store.update("owner-a", {"response_style": "concise"})
    store.update("owner-a", {"response_style": "expanded"})
    restored = store.restore("owner-a", 1, expected_revision=2)
    assert restored["revision"] == 3
    assert restored["preferences"]["response_style"] == "concise"
    assert len(store.history("owner-a")) == 3

def test_revision_conflict_and_unsupported_keys_are_rejected(tmp_path):
    store = OwnerPreferenceStore(str(tmp_path / "prefs.db"))
    store.update("owner-a", {"autonomy_level": "balanced"})
    with pytest.raises(ValueError, match="revision conflict"):
        store.update("owner-a", {"response_style": "new"}, expected_revision=0)
    with pytest.raises(ValueError, match="supported owner preference keys"):
        store.update("owner-a", {"disable_access_checks": True})

def test_invalid_preference_values_are_rejected(tmp_path):
    store = OwnerPreferenceStore(str(tmp_path / "prefs.db"))
    with pytest.raises(ValueError):
        store.update("owner-a", {"autonomy_level": "unrestricted"})
    with pytest.raises(ValueError):
        store.update("owner-a", {"learning_goals": "not-a-list"})
    with pytest.raises(LookupError):
        store.restore("owner-a", 99)
