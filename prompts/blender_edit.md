You receive the current working mesh and an automatic BEFORE-EDIT selection
overlay (orange) with measured bounds and surrounding context. Inspect the
selection: a rough box is not guaranteed to isolate the named part. If it
includes ambiguous neighbors or unsupported hidden geometry, return no_change.
The region is fixed for this attempt; do not broaden it through parameters.

Return {"action":"no_change","reason":"...","uncertainty":"..."} or:
{"action":"edit","selection_confirmed":true,"reason":"Reference-supported intended correction...",
 "uncertainty":"...","operations":[...]}

Operations are executed as deterministic Blender Python/BMesh code, supplied by
the runtime and exported with the editing program. Return explicit parameters,
not arbitrary executable code or hardcoded vertex indices. Choose 1–4:

- {"op":"translate","delta":[dx,dy,dz],"strength":1}
- {"op":"scale","center":[x,y,z],"factors":[sx,sy,sz],"strength":1}
  Change a region's proportions or cross-section; factors >0 and <=2.
- {"op":"rotate","center":[x,y,z],"axis":[ax,ay,az],"degrees":10,"strength":1}
- {"op":"bend","center":[x,y,z],"axis":"z","direction":[dx,dy,dz],"curvature":0.1,"strength":1}
  Quadratic curvature displacement direction*curvature*(coordinate-center)^2.
- {"op":"smooth","iterations":1,"strength":0.15}
  Targeted neighbor averaging, preserving boundary and sharp edges; <=8 passes.
- {"op":"delete","supported_artifact":"Specific visible evidence that this is an unwanted artifact"}
- {"op":"repair","merge_distance":0.0001,"fill_sides":4}
  Merge interior selected vertices at <=1% of model diagonal; fill local holes
  with <=12 boundary edges (0 disables hole filling).
- {"op":"extrude","delta":[dx,dy,dz],"reference_support":"Specific missing visible geometry"}
  Add geometry by extruding fully selected faces of the existing mesh.

strength is 0..1, multiplied by smooth selection falloff. Transforms affect
selected vertices only. A topology operation (delete/repair/extrude) must be
LAST; a subsequent edit must reselect from current geometry. All displacements
must stay below 25% of model diagonal. New holes, fragments, nonmanifold edges,
degenerate faces or checked self-intersections are rejected relative to the
existing input baseline. Do not globally smooth or decimate. Preserve accepted
improvements and unaffected geometry. On a rejection, repair the parameters
using the supplied failure reason; no change is permitted if evidence is weak.
