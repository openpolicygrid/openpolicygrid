"""Derive a small synthetic actor-center raster from a scoped policy request."""
import math

from .policy_input import observation_vector


RASTER_SCHEMA = "opg.policy-raster.v1"
SIZE = 33
METRES_PER_CELL = 1.0
CENTER = SIZE // 2
_ROLES = ("car", "walker")


def rasterize(request):
    """Return immutable row-major role planes and explicit peer presence metadata."""
    ego_x, ego_y, _, _, peer_x, peer_y, _, _, visible = observation_vector(request)
    role = request["role"]
    grids = {name: [[0] * SIZE for _ in range(SIZE)] for name in _ROLES}
    grids[role][CENTER][CENTER] = 1
    peer_state = "absent"
    if visible:
        # Ties go toward the higher coordinate, even for negative offsets.
        col = CENTER + math.floor((peer_x - ego_x) / METRES_PER_CELL + 0.5)
        row = CENTER + math.floor((peer_y - ego_y) / METRES_PER_CELL + 0.5)
        peer_state = "outside"
        if 0 <= row < SIZE and 0 <= col < SIZE:
            peer_role = "walker" if role == "car" else "car"
            grids[peer_role][row][col] = 1
            peer_state = "marked"
    return {
        "schema": RASTER_SCHEMA,
        "role": role,
        "tick": request["tick"],
        "size": SIZE,
        "metres_per_cell": METRES_PER_CELL,
        "peer_state": peer_state,
        "planes": {name: tuple(map(tuple, rows)) for name, rows in grids.items()},
    }
