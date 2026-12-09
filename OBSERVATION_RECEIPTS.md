# Record the scoped observation issued for an applied action

Start a trusted local kinematic room with `opg server --decision-receipts --trace room.jsonl`.
Without that opt-in, the room does not issue observation receipts. The browser
and `run_live_policy` forward the receipt from the current observation only when
submitting its action. The policy callback does not receive the receipt.

A direct Python controller can opt in while remaining compatible with older rooms:

```python
observation = client.observe()
if observation["ego"] is not None:
    receipt = observation.pop("observation_receipt", None)
    tick = observation["tick"]
    action = decide(observation)
    client.submit(action, tick=tick + 2, source_observation_tick=tick,
                  observation_receipt=receipt)
```

Keep the receipt transient. It is bound to one actor's issued observation,
expires, and is single-use. It is not authorization to control a role. Do not
log or persist it, use it in a URL, send it to a controller, or retry an
ambiguous submission. A staged `/ready` action does not use a receipt.

Only a fresh **applied** command with a matching receipt gets an
`issued_observation` entry. That entry contains scoped pose, road, and tick
fields, not opaque receipts, actor IDs, or credentials. Holds and fallbacks
are not new decisions. The issued snapshot shows what the room sent, not
what a policy used, what a person perceived, or a verified human training
label. Client-reported source ticks without a receipt remain distinct and
may only support reconstructed observations.
