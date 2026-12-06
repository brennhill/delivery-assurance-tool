"""Sign an in-toto statement with Sigstore keyless signing, using the CI's ambient OIDC identity.

``sigstore`` is an optional dependency (``delivery-assurance-tool[sigstore]``); it is imported only
when a decision is to be signed.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from delivery_assurance.evidence.signature.signature_domain import SignatureUnavailableError
from delivery_assurance.platform.documents import GateError

if TYPE_CHECKING:
    from sigstore.sign import SigningContext

MISSING_SIGNER = "install delivery-assurance-tool[sigstore] to sign the decision"
NO_CREDENTIAL = (
    "no ambient OIDC credential was found, run in CI with an identity token "
    "(for example GitHub Actions with id-token: write)"
)


def _ambient_credential() -> str | None:
    from sigstore.oidc import detect_credential  # noqa: PLC0415

    return detect_credential()


def _production_context() -> "SigningContext":
    from sigstore.models import ClientTrustConfig  # noqa: PLC0415
    from sigstore.sign import SigningContext  # noqa: PLC0415

    return SigningContext.from_trust_config(ClientTrustConfig.production())


@dataclass(frozen=True)
class SigstoreSigner:
    credential: Callable[[], str | None] = _ambient_credential
    signing_context: Callable[[], "SigningContext"] = _production_context

    def sign_statement(self, statement: bytes) -> str:
        try:
            from sigstore.dsse import Statement  # noqa: PLC0415
            from sigstore.errors import Error  # noqa: PLC0415
            from sigstore.oidc import IdentityToken  # noqa: PLC0415
        except ImportError:
            raise SignatureUnavailableError(MISSING_SIGNER) from None
        try:
            raw = self.credential()
        except Error as error:
            raise GateError(f"could not detect an OIDC credential: {error}") from error
        if not raw:
            raise GateError(NO_CREDENTIAL)
        try:
            token = IdentityToken(raw)
            with self.signing_context().signer(token, cache=False) as signer:
                return signer.sign_dsse(Statement(statement)).to_json()
        except (Error, OSError, ValueError) as error:
            raise GateError(f"decision signing failed: {error}") from error
