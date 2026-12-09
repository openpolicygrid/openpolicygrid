# Indexed work orders

Open the work order before touching the repository. **Wave is graph depth**, not a directive to build conditional features. Hard prerequisites are IDs in the right column; native-only additions to CPU work are guarded in the cards and [execution rules](04-EXECUTION.md).

## Wave 0

| Work order | Accountable role | Hard prerequisites |
|---|---|---|
| [T01 · Reconcile the source baseline before dispatch](tasks/01-source.md) | Release integrator | None |
| [T02 · Select a compatible native simulator host](tasks/02-physics-host.md) | Native runtime lead | None |
| [T03 · Pre-register the experiment and failure criterion](tasks/03-research-protocol.md) | Research lead | None |
| [T04 · Record reuse and redistribution boundaries](tasks/04-dependency-rights.md) | Release counsel liaison | None |

## Wave 1

| Work order | Accountable role | Hard prerequisites |
|---|---|---|
| [T05 · Freeze the local seat and tick contract](tasks/05-room-contract.md) | Protocol engineer | T01 |
| [T06 · Rebuild a portable trusted preview](tasks/06-archive.md) | Packaging engineer | T01 |
| [T07 · Run trusted ARM jobs without coupling accounts](tasks/07-pi-lane.md) | Build coordinator | T01 |
| [T14 · Define consent and discard rules before human use](tasks/14-privacy.md) | Pilot steward | T03, T04 |
| [T21 · Survey one native-map crossing before using coordinates](tasks/21-site-anchor.md) | Native map lead | T02, T04 |

## Wave 2

| Work order | Accountable role | Hard prerequisites |
|---|---|---|
| [T08 · Specify what a controller can observe](tasks/08-role-perception.md) | Policy SDK lead | T05 |
| [T09 · Prove scheduling, fallback and application](tasks/09-scheduler.md) | Room runtime engineer | T05 |
| [T10 · Separate normal endings from broken trials](tasks/10-termination.md) | Evidence engineer | T05 |
| [T22 · Enforce sole tick ownership and quarantine bad hosts](tasks/22-native-lease.md) | Native runtime lead | T02, T05 |

## Wave 3

| Work order | Accountable role | Hard prerequisites |
|---|---|---|
| [T11 · Make a human-ready schematic without extra policy data](tasks/11-human-ui.md) | Human interface engineer | T08, T09, T10 |
| [T12 · Ship caller-owned policy examples for both roles](tasks/12-sdk.md) | Policy SDK lead | T08, T09 |
| [T13 · Bind evidence without inventing a new trace format](tasks/13-traces.md) | Evidence engineer | T09, T10 |
| [T23 · Make native contact evidence explicit and honest](tasks/23-native-contact.md) | Native evidence lead | T08, T21, T22 |
| [T35 · Measure interactive pacing before saying real time](tasks/35-capacity.md) | Performance lead | T09 |

## Wave 4

| Work order | Accountable role | Hard prerequisites |
|---|---|---|
| [T15 · Run the genuine two-person feasibility trial](tasks/15-two-person.md) | Pilot steward | T06, T11, T14 |
| [T16 · Define exactly what a captured start reconstructs](tasks/16-case-start.md) | Experiment engineer | T13 |
| [T24 · Qualify the existing bounded CARLA runner](tasks/24-native-smoke.md) | Native runtime lead | T21, T22, T23 |

## Wave 5

| Work order | Accountable role | Hard prerequisites |
|---|---|---|
| [T17 · Make fair responsive comparisons the default claim](tasks/17-matching.md) | Research lead | T03, T12, T16 |
| [T25 · Adapt two independent policies to the guarded native runner](tasks/25-native-ports.md) | Native SDK integrator | T12, T24 |
| [T28 · Decide simulator support and ScenarioRunner boundary](tasks/28-migration.md) | Principal reviewer | T04, T24 |

## Wave 6

| Work order | Accountable role | Hard prerequisites |
|---|---|---|
| [T18 · Score progress and conflict without rewarding stalling](tasks/18-metrics.md) | Measurement engineer | T03, T17 |
| [T20 · Share the minimum reproducible artifact](tasks/20-handoff.md) | Evidence engineer | T14, T17 |
| [T26 · Deliver simultaneous native manual and automatic seats](tasks/26-native-live.md) | Native interaction lead | T11, T24, T25 |
| [T27 · Compare fresh native arms without cross-backend fiction](tasks/27-native-comparison.md) | Research integrator | T17, T23, T24, T25 |

## Wave 7

| Work order | Accountable role | Hard prerequisites |
|---|---|---|
| [T19 · Quantify uncertainty across encounters, not frames](tasks/19-cohort.md) | Statistician | T17, T18 |
| [T41 · Make a release-specific verification matrix](tasks/41-conformance.md) | QA integrator | T05, T06, T09, T10, T12, T13, T18, T20 |

## Wave 8

| Work order | Accountable role | Hard prerequisites |
|---|---|---|
| [T29 · Obtain an independent reproduction before hosting](tasks/29-repro.md) | Developer experience lead | T06, T12, T19, T20 |
| [T42 · Prepare a local-first source PR and release candidate](tasks/42-release.md) | Release integrator | T01, T04, T06, T20, T41 |

## Wave 9

| Work order | Accountable role | Hard prerequisites |
|---|---|---|
| [T30 · Decide whether there is an arena worth hosting](tasks/30-pilot-decision.md) | Product/research PI | T15, T19, T20, T29 |

## Wave 10

| Work order | Accountable role | Hard prerequisites |
|---|---|---|
| [T31 · Provide a gateway without exposing the local preview server](tasks/31-gateway.md) | Platform engineer | T08, T09, T10, T30 |
| [T32 · Separate signup, consent, session and seat authority](tasks/32-identity.md) | Identity engineer | T14, T30 |
| [T33 · Allocate one authoritative owner per room](tasks/33-allocation.md) | Control-plane lead | T30 |
| [T36 · Maintain a private artifact lifecycle](tasks/36-storage.md) | Storage engineer | T14, T20, T30 |

## Wave 11

| Work order | Accountable role | Hard prerequisites |
|---|---|---|
| [T34 · Define latency classes and bounded streaming queues](tasks/34-backpressure.md) | Transport engineer | T09, T31, T32, T33 |

## Wave 12

| Work order | Accountable role | Hard prerequisites |
|---|---|---|
| [T37 · Prove multi-user boundaries before external access](tasks/37-isolation.md) | Security reviewer | T31, T32, T33, T34, T36 |
| [T38 · Report useful metrics without leaking players](tasks/38-observability.md) | Reliability engineer | T34, T35, T36 |

## Wave 13

| Work order | Accountable role | Hard prerequisites |
|---|---|---|
| [T39 · Select and bound deployment topology and costs](tasks/39-deployment.md) | Site reliability lead | T30, T33, T35, T37, T38 |

## Wave 14

| Work order | Accountable role | Hard prerequisites |
|---|---|---|
| [T40 · Operate failures, upgrades and deletion](tasks/40-recovery.md) | Operations lead | T36, T37, T38, T39 |

## Wave 15

| Work order | Accountable role | Hard prerequisites |
|---|---|---|
| [T43 · Run the hosted closed-alpha user journey](tasks/43-onboarding.md) | Product engineer | T29, T34, T37, T39, T40 |

## Wave 16

| Work order | Accountable role | Hard prerequisites |
|---|---|---|
| [T44 · Publish only the scope the evidence supports](tasks/44-public-decision.md) | Principal reviewer | T19, T30, T40, T42, T43 |

