from django.shortcuts import render
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from .serializers import RouteRequestSerializer
from .services.exceptions import FuelRouteError
from .services.planner import plan_trip


def _plan_from(data):
    """Validate input and run the planner. Returns (plan, None) or (None, (body, status))."""
    serializer = RouteRequestSerializer(data=data)
    if not serializer.is_valid():
        return None, ({"error": "invalid_request", "detail": serializer.errors}, status.HTTP_400_BAD_REQUEST)
    try:
        return plan_trip(serializer.validated_data["start"], serializer.validated_data["finish"]), None
    except FuelRouteError as exc:
        return None, (exc.as_dict(), exc.status_code)


class RouteView(APIView):
    """Optimal fuel stops and total fuel cost for a driving route between two US locations.

    POST /api/route/  {"start": "New York, NY", "finish": "Los Angeles, CA"}
    GET  /api/route/?start=New+York,+NY&finish=Los+Angeles,+CA
    """

    def get(self, request):
        return self._handle(request.query_params)

    def post(self, request):
        return self._handle(request.data)

    def _handle(self, data):
        plan, error = _plan_from(data)
        if error:
            return Response(*error)
        return Response(plan)


def route_map(request):
    """HTML page (Leaflet) drawing the route, endpoints and fuel stops."""
    plan, error = _plan_from(request.GET)
    if error:
        body, code = error
        return render(request, "fuelroute/map.html", {"error": body, "query": request.GET}, status=code)
    map_data = {
        "geometry": plan["route"]["geometry"],
        "start": plan["start"],
        "finish": plan["finish"],
        "stops": plan["fuel_stops"],
    }
    return render(request, "fuelroute/map.html", {"plan": plan, "map_data": map_data, "query": request.GET})
