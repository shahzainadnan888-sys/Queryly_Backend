"""Providers that turn a prompt into an image.

The abstraction exists so the rest of the application never names a vendor: the
service asks the registry for whichever provider the deployment configured, and
gets back something satisfying :class:`ImageProvider`.

**Pollinations is implemented for real.** It needs no credential, so the
endpoint works out of the box rather than shipping as a stub that has never
executed — an interface with no working implementation behind it tends not to
survive contact with the second one.

The remaining providers are declared but unconfigured. Each raises a specific,
actionable error naming the credential it needs, rather than failing somewhere
deep in an HTTP call. Adding one is: implement :meth:`ImageProvider.generate`,
register it, done.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Final, Protocol, runtime_checkable
from urllib.parse import quote

import httpx

from app.common.enums import ImageProvider as ProviderName
from app.common.enums import ImageQuality
from app.core.config import Settings, settings
from app.core.exceptions import ImageGenerationError
from app.core.http import build_client
from app.core.logging import get_logger

log = get_logger(__name__)

#: Free, keyless endpoint. Rate-limited and best-effort, which is exactly the
#: right trade for a default a developer meets before configuring anything.
_POLLINATIONS_URL: Final[str] = "https://image.pollinations.ai/prompt/{prompt}"

#: How long to wait for an image. Generation is slow — far slower than a chat
#: completion — so this is well above the platform default.
_GENERATION_TIMEOUT_SECONDS: Final[float] = 120.0

#: Content types an image endpoint may legitimately answer with.
_IMAGE_TYPES: Final[frozenset[str]] = frozenset(
    {"image/png", "image/jpeg", "image/webp", "image/gif"}
)

#: Extension to store each content type under.
_EXTENSIONS: Final[dict[str, str]] = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
}


@dataclass(frozen=True, slots=True)
class GeneratedImageData:
    """An image a provider produced.

    Attributes:
        content: The raw image bytes.
        content_type: MIME type the provider returned.
        extension: Extension to store the file under, including the dot.
        seed: Seed the provider used, when it reports one.
        generation_time_ms: How long the provider took.
    """

    content: bytes
    content_type: str
    extension: str
    seed: int | None
    generation_time_ms: int


@runtime_checkable
class ImageProvider(Protocol):
    """Something that turns a prompt into image bytes."""

    #: Which provider this is, as recorded against a generation.
    name: ProviderName

    @property
    def is_available(self) -> bool:
        """Whether this provider is configured and usable."""
        ...

    async def generate(
        self,
        prompt: str,
        *,
        width: int,
        height: int,
        negative_prompt: str | None = None,
        seed: int | None = None,
        quality: ImageQuality = ImageQuality.STANDARD,
    ) -> GeneratedImageData:
        """Produce an image, or raise :class:`ImageGenerationError`."""
        ...

    async def aclose(self) -> None:
        """Release any resources the provider holds."""
        ...


class PollinationsProvider:
    """Generates images through Pollinations' keyless endpoint."""

    name = ProviderName.POLLINATIONS

    def __init__(self, config: Settings | None = None) -> None:
        """Prepare the provider.

        The HTTP client is built lazily: most requests never generate an image,
        and holding a connection pool open for a feature nobody used wastes
        file descriptors in every worker.

        Args:
            config: Settings instance. Defaults to the global singleton.
        """
        self._settings = config or settings
        self._client: httpx.AsyncClient | None = None

    @property
    def is_available(self) -> bool:
        """Always ``True``: this provider needs no credential."""
        return True

    async def generate(
        self,
        prompt: str,
        *,
        width: int,
        height: int,
        negative_prompt: str | None = None,
        seed: int | None = None,
        quality: ImageQuality = ImageQuality.STANDARD,
    ) -> GeneratedImageData:
        """Produce an image from a prompt.

        Args:
            prompt: What to draw.
            width: Requested width in pixels.
            height: Requested height in pixels.
            negative_prompt: What to keep out. Folded into the prompt, since
                this endpoint has no separate parameter for it.
            seed: Seed to reproduce an earlier result.
            quality: Requested fidelity; raises the model tier.

        Returns:
            The image and what it took to make it.

        Raises:
            ImageGenerationError: If the provider failed, timed out, or
                answered with something that is not an image.
        """
        described = prompt if not negative_prompt else f"{prompt} | avoid: {negative_prompt}"
        params: dict[str, str | int] = {
            "width": width,
            "height": height,
            "nologo": "true",
            # Their default model watermarks and adds its own flourishes;
            # "flux" is the closest thing to a faithful render.
            "model": "flux" if quality is not ImageQuality.LOW else "turbo",
        }
        if seed is not None:
            params["seed"] = seed

        started = time.perf_counter()
        try:
            response = await self._http().get(
                _POLLINATIONS_URL.format(prompt=quote(described, safe="")), params=params
            )
            response.raise_for_status()
        except httpx.TimeoutException as exc:
            raise ImageGenerationError(
                "The image provider did not answer in time. Please try again."
            ) from exc
        except httpx.HTTPStatusError as exc:
            raise ImageGenerationError(
                f"The image provider rejected the request ({exc.response.status_code})."
            ) from exc
        except httpx.HTTPError as exc:
            raise ImageGenerationError("The image provider could not be reached.") from exc

        content_type = (response.headers.get("content-type") or "").split(";")[0].strip()
        if content_type not in _IMAGE_TYPES:
            # An error page answered with 200 would otherwise be stored as an
            # image and served to the user as a broken file.
            raise ImageGenerationError(
                "The image provider returned something that is not an image.",
                details={"content_type": content_type or None},
            )
        if not response.content:
            raise ImageGenerationError("The image provider returned an empty response.")

        return GeneratedImageData(
            content=response.content,
            content_type=content_type,
            extension=_EXTENSIONS[content_type],
            seed=seed,
            generation_time_ms=int((time.perf_counter() - started) * 1000),
        )

    async def aclose(self) -> None:
        """Close the HTTP client, if one was ever opened."""
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    def _http(self) -> httpx.AsyncClient:
        """Return the client, building it on first use."""
        if self._client is None:
            self._client = build_client(
                timeout_seconds=_GENERATION_TIMEOUT_SECONDS,
                headers={"User-Agent": self._settings.USER_AGENT},
                config=self._settings,
            )
        return self._client


class UnconfiguredProvider:
    """A provider that has been declared but not implemented yet.

    Exists so the registry can answer for every member of
    :class:`~app.common.enums.ImageProvider` and the failure is a clear,
    actionable message naming what is missing — rather than a ``KeyError``, or
    worse, a silent fall-through to a different provider than the one the
    deployment asked for.
    """

    def __init__(self, name: ProviderName, *, requires: str) -> None:
        """Record which provider this stands in for.

        Args:
            name: The provider that is not available.
            requires: What a deployment would have to supply to enable it.
        """
        self.name = name
        self._requires = requires

    @property
    def is_available(self) -> bool:
        """Always ``False``."""
        return False

    async def generate(
        self,
        prompt: str,
        *,
        width: int,
        height: int,
        negative_prompt: str | None = None,
        seed: int | None = None,
        quality: ImageQuality = ImageQuality.STANDARD,
    ) -> GeneratedImageData:
        """Refuse, naming what the provider would need.

        Raises:
            ImageGenerationError: Always.
        """
        raise ImageGenerationError(
            f"The {self.name.value} image provider is not configured on this "
            f"deployment. It requires {self._requires}.",
            details={"provider": self.name.value, "requires": self._requires},
        )

    async def aclose(self) -> None:
        """Nothing to release."""
        return None


#: What each unimplemented provider would need before it could be enabled.
_REQUIREMENTS: Final[dict[ProviderName, str]] = {
    ProviderName.OPENAI: "an OpenAI API key and the images client",
    ProviderName.FLUX: "a Black Forest Labs API key",
    ProviderName.STABLE_DIFFUSION: "a Stability AI API key",
    ProviderName.COMFYUI: "the URL of a reachable ComfyUI instance",
}


class ImageProviderRegistry:
    """Resolves the provider a deployment has configured.

    Instances are cached per name so a provider's connection pool is shared
    across requests rather than rebuilt for each one.
    """

    def __init__(self, config: Settings | None = None) -> None:
        """Prepare the registry.

        Args:
            config: Settings instance. Defaults to the global singleton.
        """
        self._settings = config or settings
        self._instances: dict[ProviderName, ImageProvider] = {}

    @property
    def default(self) -> ProviderName:
        """Return the provider used when a caller names none."""
        return ProviderName.POLLINATIONS

    def get(self, name: ProviderName | None = None) -> ImageProvider:
        """Return a provider by name.

        Args:
            name: Provider to use. Defaults to the deployment's default.

        Returns:
            The provider, which may be unconfigured — ask ``is_available``
            before relying on it.
        """
        resolved = name or self.default
        if resolved not in self._instances:
            self._instances[resolved] = self._build(resolved)
        return self._instances[resolved]

    def available(self) -> list[str]:
        """Return the names of every provider that can currently be used."""
        return [provider.value for provider in ProviderName if self.get(provider).is_available]

    async def aclose(self) -> None:
        """Release every provider this registry has built."""
        for provider in self._instances.values():
            await provider.aclose()
        self._instances.clear()

    def _build(self, name: ProviderName) -> ImageProvider:
        """Construct the provider named ``name``."""
        if name is ProviderName.POLLINATIONS:
            return PollinationsProvider(self._settings)
        return UnconfiguredProvider(name, requires=_REQUIREMENTS[name])


#: Process-wide registry, so connection pools are shared between requests.
_registry: ImageProviderRegistry | None = None


def get_image_registry(config: Settings | None = None) -> ImageProviderRegistry:
    """Return the shared image-provider registry.

    Args:
        config: Settings instance. Used only when building it the first time.

    Returns:
        The registry.
    """
    global _registry
    if _registry is None:
        _registry = ImageProviderRegistry(config)
    return _registry


async def close_image_providers() -> None:
    """Close every provider the shared registry built."""
    global _registry
    if _registry is not None:
        await _registry.aclose()
        _registry = None


__all__ = [
    "GeneratedImageData",
    "ImageProvider",
    "ImageProviderRegistry",
    "PollinationsProvider",
    "UnconfiguredProvider",
    "close_image_providers",
    "get_image_registry",
]
