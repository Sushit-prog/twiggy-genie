from __future__ import annotations


class CommerceError(Exception):
    code = "commerce_error"
    status_code = 400

    def __init__(self, message: str, *, details: object = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details


class AuthError(CommerceError):
    code = "unauthorized"
    status_code = 401


class ProfileMissingError(CommerceError):
    code = "profile_missing"
    status_code = 403


class PolicyViolationError(CommerceError):
    code = "policy_violation"
    status_code = 422
    category = "policy"


class DietViolationError(PolicyViolationError):
    code = "diet_violation"
    category = "diet"


class AllergenViolationError(PolicyViolationError):
    code = "allergen_violation"
    category = "allergen"


class BudgetExceededError(PolicyViolationError):
    code = "budget_exceeded"
    category = "budget"


class ConflictingFilterError(CommerceError):
    code = "conflicting_filter"
    status_code = 422


class EtaCoordinatesRequiredError(CommerceError):
    code = "eta_coordinates_required"
    status_code = 422


class LifecycleTransitionError(CommerceError):
    code = "invalid_lifecycle_transition"
    status_code = 409
