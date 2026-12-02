"""Domain errors. Each carries the HTTP status the API should answer with."""


class FuelRouteError(Exception):
    status_code = 400
    code = "error"

    def __init__(self, message: str, **details):
        super().__init__(message)
        self.message = message
        self.details = details

    def as_dict(self) -> dict:
        body = {"error": self.code, "detail": self.message}
        if self.details:
            body.update(self.details)
        return body


class LocationError(FuelRouteError):
    """A start/finish value could not be parsed, resolved, or is outside the US."""

    status_code = 400
    code = "invalid_location"


class RouteNotFoundError(FuelRouteError):
    """The routing provider found no drivable route between the two points."""

    status_code = 422
    code = "route_not_found"


class InfeasibleRouteError(FuelRouteError):
    """Some stretch of the route is longer than the vehicle range with no station."""

    status_code = 422
    code = "no_fuel_coverage"


class RoutingServiceError(FuelRouteError):
    """The external routing provider failed or timed out."""

    status_code = 502
    code = "routing_unavailable"
