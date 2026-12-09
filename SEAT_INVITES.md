# Assign seats in a local room

Run a trusted local kinematic room with a **new** private output file:

```sh
opg server --paired-start --seat-invites ./seat-invites.json --trace room.jsonl
```

The file contains separate one-use car and pedestrian invites under `invites`.
Keep it private; do not commit, upload or publish it. An operator gives each
local participant only the invite for their assigned role. Do not send it as a
URL, command-line argument or chat message. Unused invites stop working when
the room stops. If a seat was claimed and then released, its invite is spent;
restart with a new private file to assign fresh invites. Do not overwrite an
existing invite file. Admission assigns a role, not a person's identity.

Open the room at the printed **127.0.0.1** URL. Enter the invite in **Seat
invite**, then click the assigned role. The field is cleared on the attempt.
Continue with the regular controls; the invite is not the actor credential.
Without opt-in gating, leave the field empty.

For an independent policy using the Python SDK:

```python
from getpass import getpass
from opg.client import LiveClient

client = LiveClient("walker")  # add url= if the room uses a non-default port
try:
    client.join(invite=getpass("Pedestrian seat invite: "))
    observation = client.observe()
    # Use the normal paired-start handshake if enabled, then submit actions.
finally:
    client.release()
```

This is a loopback facility for trusted local operators, not remote
authentication, encrypted transport or permission to expose a room to the
network. Existing ungated workflows remain unchanged.
