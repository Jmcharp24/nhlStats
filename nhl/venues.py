"""Venue coordinates (lat, lon) for travel distances, keyed by the NHL API's venue name.

Renamed arenas are listed under every name they have had in the data. Unknown venues fall back
to the home team's usual arena (see features.py), so a missing name never breaks a build, but
add new ones here (outdoor games, Global Series) to keep distances exact.
"""
import math

VENUES = {
    # Arenas
    "TD Garden": (42.3662, -71.0621),
    "Scotiabank Arena": (43.6435, -79.3791),
    "Enterprise Center": (38.6268, -90.2027),
    "T-Mobile Arena": (36.1029, -115.1784),
    "Prudential Center": (40.7334, -74.1711),
    "Madison Square Garden": (40.7505, -73.9934),
    "UBS Arena": (40.7117, -73.7257),
    "Little Caesars Arena": (42.3411, -83.0553),
    "Centre Bell": (45.4961, -73.5693),
    "SAP Center at San Jose": (37.3328, -121.9012),
    "Rogers Place": (53.5469, -113.4979),
    "PPG Paints Arena": (40.4395, -79.9893),
    "Nationwide Arena": (39.9693, -83.0061),
    "Capital One Arena": (38.8981, -77.0209),
    "Canada Life Centre": (49.8928, -97.1436),
    "Ball Arena": (39.7487, -105.0077),
    "American Airlines Center": (32.7905, -96.8103),
    "Rogers Arena": (49.2778, -123.1089),
    "Honda Center": (33.8078, -117.8765),
    "Crypto.com Arena": (34.0430, -118.2673),
    "Canadian Tire Centre": (45.2969, -75.9272),
    "United Center": (41.8807, -87.6742),
    "Scotiabank Saddledome": (51.0374, -114.0519),
    "KeyBank Center": (42.8750, -78.8764),
    "Climate Pledge Arena": (47.6221, -122.3540),
    "Bridgestone Arena": (36.1592, -86.7785),
    "Amerant Bank Arena": (26.1584, -80.3256),
    "PNC Arena": (35.8033, -78.7219),
    "Lenovo Center": (35.8033, -78.7219),
    "Delta Center": (40.7683, -111.9011),
    "Mullett Arena": (33.4269, -111.9325),
    "Wells Fargo Center": (39.9012, -75.1720),
    "Xfinity Mobile Arena": (39.9012, -75.1720),
    "Amalie Arena": (27.9427, -82.4518),
    "Benchmark International Arena": (27.9427, -82.4518),
    "Xcel Energy Center": (44.9448, -93.1010),
    "Grand Casino Arena": (44.9448, -93.1010),
    # Outdoor games
    "Commonwealth Stadium, Edmonton": (53.5597, -113.4763),
    "MetLife Stadium": (40.8135, -74.0745),
    "Ohio Stadium": (40.0017, -83.0197),
    "Princess Auto Stadium": (49.8077, -97.1430),
    "Raymond James Stadium": (27.9759, -82.5033),
    "T-Mobile Park": (47.5914, -122.3325),
    "Wrigley Field": (41.9484, -87.6553),
    "loanDepot park": (25.7781, -80.2197),
    # Global Series (Europe)
    "Avicii Arena": (59.2936, 18.0833),        # Stockholm
    "O2 Czech Republic": (50.1047, 14.4936),   # Prague
    "Nokia Arena": (61.4936, 23.7700),         # Tampere
    "Veikkaus Arena": (60.2058, 24.9286),      # Helsinki
    "PSD Bank Dome": (51.2617, 6.7333),        # Düsseldorf
}


def miles(a, b):
    """Great-circle distance in miles between two (lat, lon) points."""
    if a is None or b is None:
        return None
    (la1, lo1), (la2, lo2) = [(math.radians(x), math.radians(y)) for x, y in (a, b)]
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 3958.8 * 2 * math.asin(math.sqrt(h))
