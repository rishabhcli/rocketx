# Proposal: first-flight destination `sso_polar` at azimuth −15° (was `leo_return` at 45°)

**Status:** DRAFT, needs team agreement (plan change: research/05 §6 and §12, research/06 §6).
**Author:** Blar (S2). **Affects:** Dhruva (S4: kit destination, GEO option), AVemmos (S5: site program environment), Catherine (S1: daemon launch batch), Rishabh (S3: Strategist directive).
**Code so far:** `ground_segment/twin/sweep.py` reads the launch site from the catalog and defaults to `earth_esrange` (commit 80f04aa). Nothing in other owners' paths is changed.

## Why

`whoami` gives our home spaceport as **`earth_esrange`**, not Cape Canaveral. The plan's launch geometry assumed the Cape (28.57°N, corridor 35°–120°): azimuth 45° flies straight into `leo_return` (51.64°) with a 3.95 m/s residual, the tuple (45.0, 288.83, 3.95) in research/05 §6.

Esrange, from the catalog: **67.893°N, 330 m elevation, azimuth corridor −15° to 95°**.

An orbit always passes over its launch site, so the lowest inclination reachable by direct ascent equals the site latitude: `cos(inc) = cos(lat) × sin(az)` (PHYSICS_SPEC §2). From 67.9°N we can't fly directly into any orbit below about 68°. `leo_return`'s ground track never goes north of 51.64°, so reaching it costs a 16° plane change in orbit.

## Numbers

Plane change: `dv_plane = 2 × v_orb × sin(|Δi| / 2)` (PHYSICS_SPEC §2). The rest comes from the S2 twin (Esrange, shear 9 m/s, nominal seed; the Hohmann burns go from the insertion orbit to the node altitude).

| | `leo_return` (400 km, 51.64°) | `sso_polar` (620 km, 97.6°) |
| --- | --- | --- |
| Best azimuth inside −15°..95° | 90° → 67.9°, 16° short | −15° → 95.6°, 2° short |
| Rotational assist | +175 m/s | −45 m/s |
| Plane change | **2,168 m/s** | **269 m/s** |
| Plane change + climb to node altitude | 2,255 m/s | 478 m/s |
| S2 margin with the 9.25 t kit (3,118 m/s after SECO) | 863 m/s | **2,640 m/s** |
| S2 margin at the 13.5 t limit (2,261 m/s after SECO) | **−1 m/s: does not make it** | 1,776 m/s |

The −20.6° azimuth that would give 97.6° directly lies outside the corridor, so −15° plus 269 m/s is the cheapest way in. Every other Earth node costs more: `meo_ring` 1,722 m/s, `leo_freeflyer` 5,169 m/s, `leo_equatorial` 8,284 m/s, `geo_ring` 8,542 m/s of plane change alone.

The ascent itself is qualified on the twin at this geometry: G1 pass and **G2 50/50** at 0, 9.25 and 13.5 t, live shear 9 m/s and 40 m/s, max-Q 52 kPa. Peak Q stays at or below 30 kPa. Reproduce: `python -m ground_segment.twin.sweep --payload 9.25 --az -15 --shear 9`.

## What we give up

Almost nothing. From `/v1/catalog`:

| | `leo_return` | `sso_polar` |
| --- | --- | --- |
| Market hub | yes | yes |
| Lighting | continuous_orbital | continuous_orbital |
| Solar flux | 0.968 | 0.968 |
| Ambient temperature | 210 K | 198 K |
| Orbital debris | 75.6 t | 61.7 t |
| Collision risk | 100% | 100% |

The leftover S2 propellant feeds the lunar-probe stretch (research/05 §10.1). `sso_polar` leaves about 1,800 m/s more of it.

## What changes, by owner

- **S1 (daemon):** the first launch batch becomes `launch_transit {assembly_id: "asm_starter_lifter_1", destination_node: "sso_polar", launch_azimuth_deg: -15.0, kits: [...]}`. The stand's G3 runs use `spaceport_id: "earth_esrange"` and `launch_azimuth_deg: -15.0`; the stand rejects azimuths outside the corridor with a $0 400.
- **S2 (twin):** qualification envelope `destination_node = sso_polar`, `spaceport_id = earth_esrange`, azimuth −15°, `payload_mass_t_max` = kit mass (9.25 t).
- **S4 (kit):** run the kit tool with `--destination sso_polar` (its default is `leo_return`). The GEO upgrade in research/05 §8 ("GEO pays ~1.46x LEO") is likely out: going from 97.6° to 0.2° means a plane change far beyond our S2's propellant. [CONFIRM] with a Lambert check before dropping it.
- **S5 (site program):** the kit's `step_site` environment is `sso_polar`: 198 K ambient, continuous light, 100% collision risk. The `kessler_debris` and `orbital_conjunction` autonomy scenarios matter here.
- **S3 (Strategist):** the directive's first mission targets `sso_polar`.

## Caveats

- The S2 margins use the quickstart vehicle numbers (S1 9 × 890 kN, 410 t methalox; S2 2 × 580 kN, 110 t hydrolox), not yet our blueprint read back from telemetry. The first G3 nominal run calibrates them (research/05 §11). The ranking holds unless the real S2 has much less propellant than assumed.
- [CONFIRM] whether `launch_transit` takes the plane change from S2 propellant after insertion (the spec calls it the "upper-stage plane-change penalty") or from a separate budget.
