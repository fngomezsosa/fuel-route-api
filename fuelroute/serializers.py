from rest_framework import serializers

LOCATION_HELP = "A US location: 'City, ST' (e.g. 'Dallas, TX') or 'lat,lon' (e.g. '32.7767,-96.7970')."


class RouteRequestSerializer(serializers.Serializer):
    start = serializers.CharField(max_length=200, trim_whitespace=True, help_text=LOCATION_HELP)
    finish = serializers.CharField(max_length=200, trim_whitespace=True, help_text=LOCATION_HELP)

    def validate(self, attrs):
        if " ".join(attrs["start"].lower().split()) == " ".join(attrs["finish"].lower().split()):
            raise serializers.ValidationError("'start' and 'finish' must be different locations.")
        return attrs
