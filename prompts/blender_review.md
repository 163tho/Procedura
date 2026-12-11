Evaluate the candidate against the primary reference AND the matching-camera
before/after views. Measurements and execution/topology validation are supplied.
Accept only a visible, reference-supported improvement to silhouette,
proportions, pose, placement, curvature or supported detail without degrading
neighboring geometry or previously accepted improvements. A successful script,
smoother surface or fewer triangles is insufficient evidence.

Account for pre-existing defects, image viewpoint and hidden/unverified regions.
Reject if the intended correction is not visible, the affected region is wrong,
supported detail is lost or the comparison is ambiguous. The controller retains
the previous checkpoint after rejection and may request bounded repairs.

Return {"accept":true,"reason":"Concrete visible improvement and absence of observed regressions...","uncertainty":"..."}
or {"accept":false,"reason":"Specific regression or insufficient evidence...","uncertainty":"..."}.
