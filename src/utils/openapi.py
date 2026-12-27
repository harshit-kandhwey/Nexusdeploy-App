"""Status codes that every route of a kind can answer, added to the generated API description in one place."""

from flasgger import Swagger

_NO_TOKEN = "Missing, expired or revoked token"
_BAD_TOKEN = "Malformed token, or the wrong kind of token"
_NO_RECORD = "No such record"


def _add(responses, code, description):
    # A docstring's own entry wins. Its key may still be an int here, before the spec is serialised.
    if code not in {str(key) for key in responses}:
        responses[code] = {"description": description}


class Spec(Swagger):
    def get_apispecs(self, endpoint="apispec_1"):
        spec = super().get_apispecs(endpoint)
        for path, operations in spec.get("paths", {}).items():
            for operation in operations.values():
                if operation.get("security"):
                    _add(operation["responses"], "401", _NO_TOKEN)
                    _add(operation["responses"], "422", _BAD_TOKEN)
                if "{" in path:
                    _add(operation["responses"], "404", _NO_RECORD)
        return spec
