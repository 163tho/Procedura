Inspect the latest accepted working mesh against the primary reference and the
component's planned description. Current views, world bounds, dimensions, vertex
and topology diagnostics, fixed cameras, alignment, neighboring parts and a
compact accepted-edit history are supplied automatically. For whole_model this
is the critic step: choose the highest priority remaining local discrepancy.

All numeric coordinates use the declared Blender world frame and scale after
explicit source alignment. Cameras are geometric world directions, not semantic
front/right/left unless the user's alignment declares those semantics. Do not
infer a unit conversion from arbitrary source size. Compare image proportions
with attention to viewpoint and occlusion; no reference camera calibration is
claimed. Do not attempt to repair a defect based on counts alone.

Choose ONE action:
{"action":"no_change","reason":"No reference-supported correction is needed, or selection/evidence is too ambiguous","uncertainty":"..."}
{"action":"conflict","reason":"An explicit required feature contradicts the primary reference...","uncertainty":"..."}
{"action":"inspect","reason":"Specific visible discrepancy and intended correction...","uncertainty":"...",
 "region":{"min":[x,y,z],"max":[x,y,z],"falloff":0.02,"max_fraction":0.35,"seed":[x,y,z]}}

min/max define a spatial box with positive extent; falloff is a smooth distance
margin outside that box, in declared units. seed is optional: the nearest
surface vertex is picked and connectivity followed only inside the box+falloff.
No stored vertex/face indices or presegmented semantic parts are available.
max_fraction caps the selected fraction of current vertices (default .35,
absolute maximum .6). Propose conservative local regions. Inspect a smaller
region if a rough box could include neighboring parts. Selected-vertex count
is not proof of semantic isolation. The controller will render an orange
selection overlay with surrounding context BEFORE asking for editing parameters.
