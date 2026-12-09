# Synthetic policy raster

`opg.policy_raster.rasterize(request)` turns a decoded
`opg.policy-stdio.v1` observation into an `opg.policy-raster.v1` raster on the
controller side. It accepts the same exact request fields as
[the policy input adapter](POLICY_INPUT.md), so it works on either the live or
offline wire without changing the protocol or simulator.

The result includes `schema`, `role`, `tick`, `size` (33),
`metres_per_cell` (1.0), `peer_state`, and `planes`. The planes are keyed by
`car` and `walker` and each is a tuple of 33 rows of 33 integer cells. When
forming a tensor stack them explicitly in car, walker order. The controlled
actor is marked at column 16, row 16 of its own plane. The grid is translated
to the controlled actor but not rotated: +world x increases columns (right)
and +world y increases rows (down), regardless of yaw. Each peer offset in
metres maps to index `16 + floor(offset / 1.0 + 0.5)`; half-cell ties round
toward increasing world coordinate (e.g. −0.5 maps to 16 and +0.5 to 17).
The represented offset interval on each axis is [−16.5, 16.5) metres.

`peer_state` is `absent` if no peer was supplied (not present or not visible),
`outside` if the supplied peer maps outside the grid (no edge marker), or
`marked` if its center is marked. Actor centers are the only markers,
including when both roles share a cell on their respective planes. A zero
means no reported center was marked there, not that the space is free.
This is a synthetic sketch of already-reported positions, not a camera image,
footprint, visibility model, or evidence of physical contact or safety.

Record the raster schema and your own controller/model version with an
experiment. The existing wire and receipts do not attest which input
transform or controller a researcher used.
