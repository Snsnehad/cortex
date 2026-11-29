"""Embedding profiles: which vectors belong together (ADR-008, TASK-07.02).

A **profile** names one way of making vectors: model, dimensions and a version number the
operator bumps whenever vectors would change (``bge-small-en-v1.5__384__v2``). Vectors of
different profiles must never be mixed in one index, so:

* every knowledge base is **pinned** to the profile it was created with (stored on the
  row, never changed in place); its chunks record it too;
* each profile has its own Qdrant **collection** (``collection_name``);
* a deployment serves exactly one **active** profile (from settings). Work on a knowledge
  base pinned to another profile is refused (``ProfileMismatchError``) until it is
  reindexed (TASK-07.08), instead of silently embedding with a different model;
* the configuration is checked before any vector is made: the model's real dimensions
  must equal the configured ones (``check_embedding_configuration``, run when a worker
  starts), and an existing collection must have the profile's vector size
  (``check_collection``, used when collections are ensured, TASK-07.03).
"""

import hashlib
import re
from dataclasses import dataclass

from app.config.settings import EmbeddingSettings, Settings

EMBEDDING_PROFILE_MISMATCH = "EMBEDDING_PROFILE_MISMATCH"

_NOT_SLUG = re.compile(r"[^a-z0-9]+")


class EmbeddingConfigurationError(Exception):
    """The embedding configuration cannot work: refuse to start or to index."""


class ProfileMismatchError(Exception):
    """A knowledge base pinned to a profile this deployment does not serve."""

    code = EMBEDDING_PROFILE_MISMATCH

    def __init__(self, pinned: str, active: str) -> None:
        self.pinned = pinned
        self.active = active
        self.message = (
            f"This knowledge base uses the embedding profile {pinned!r}, but the server is "
            f"configured for {active!r}. The knowledge base must be reindexed first."
        )
        super().__init__(self.message)


@dataclass(frozen=True, slots=True)
class EmbeddingProfile:
    name: str
    provider: str
    model: str
    dimensions: int
    version: int

    @classmethod
    def from_settings(cls, settings: EmbeddingSettings) -> "EmbeddingProfile":
        return cls(
            name=settings.profile,
            provider=settings.provider,
            model=settings.model,
            dimensions=settings.dimensions,
            version=settings.profile_version,
        )

    def collection_name(self, prefix: str) -> str:
        return collection_name(self.name, prefix)


def collection_name(profile_name: str, prefix: str) -> str:
    """``<prefix><readable slug>_<8 hex of the name>``: readable in the Qdrant UI, safe
    characters only, and two names that slug alike (``a-b`` / ``a_b``) still differ. Only
    the name is needed, so the collection of an old profile can be found (to delete from
    it) without knowing its model."""
    slug = _NOT_SLUG.sub("_", profile_name.lower()).strip("_")
    digest = hashlib.sha256(profile_name.encode()).hexdigest()[:8]
    return f"{prefix}{slug}_{digest}"


class ProfileRegistry:
    """The profiles this deployment knows: today exactly one, the active profile."""

    def __init__(self, settings: Settings) -> None:
        self.active = EmbeddingProfile.from_settings(settings.embeddings)
        self._prefix = settings.qdrant.collection_prefix

    def require(self, name: str) -> EmbeddingProfile:
        """The profile to embed or search a knowledge base pinned to ``name`` with."""
        if name != self.active.name:
            raise ProfileMismatchError(name, self.active.name)
        return self.active

    def collection_name(self, profile: EmbeddingProfile | str) -> str:
        name = profile if isinstance(profile, str) else profile.name
        return collection_name(name, self._prefix)

    def check_collection(self, profile: EmbeddingProfile, vector_size: int) -> None:
        """An existing collection must hold vectors of the profile's size."""
        if vector_size != profile.dimensions:
            raise EmbeddingConfigurationError(
                f"Collection {self.collection_name(profile)!r} holds {vector_size}-dimensional "
                f"vectors, but profile {profile.name!r} makes {profile.dimensions}. Bump "
                "embeddings.profile_version (a new collection) instead of changing dimensions "
                "in place."
            )


def known_dimensions(settings: EmbeddingSettings) -> int | None:
    """The model's own output size, when it can be known without calling the model: from
    fastembed's model list (no download). None for a remote API (checked on every
    response instead)."""
    if settings.provider != "fastembed":
        return None
    from fastembed import TextEmbedding  # only where embeddings are made (the worker)

    for description in TextEmbedding.list_supported_models():
        if description["model"].lower() == settings.model.lower():
            return int(description["dim"])
    raise EmbeddingConfigurationError(
        f"The embedding model {settings.model!r} is not supported by fastembed."
    )


def check_embedding_configuration(settings: Settings) -> EmbeddingProfile:
    """Refuse a configuration whose dimensions do not match its model."""
    embeddings = settings.embeddings
    if embeddings.provider == "openai_compatible" and not embeddings.base_url:
        raise EmbeddingConfigurationError(
            "embeddings.base_url is required for the openai_compatible provider."
        )
    actual = known_dimensions(embeddings)
    if actual is not None and actual != embeddings.dimensions:
        raise EmbeddingConfigurationError(
            f"The model {embeddings.model!r} makes {actual}-dimensional vectors, but "
            f"embeddings.dimensions is {embeddings.dimensions}."
        )
    return EmbeddingProfile.from_settings(embeddings)
