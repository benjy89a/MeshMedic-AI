"""Build app/assets/stanford_bunny.obj from the Stanford 3D Scanning Repository bunny.

Source: https://graphics.stanford.edu/data/3Dscanrep/  (bunny.tar.gz -> bunny/reconstruction/bun_zipper.ply)
Credit: Stanford University Computer Graphics Laboratory. Used for non-commercial demo purposes.

Steps
  1. Cap the scan holes on the underside (fan-triangulate each boundary loop to its centroid).
  2. Decimate to TARGET_FACES with quadric decimation.
  3. Keep the largest body, drop degenerate/duplicate faces, fix winding so volume > 0.
  4. Center the bounding box at the origin and scale so max(extents) == TARGET_EXTENT.
  5. Verify: watertight, manifold, no duplicates/degenerates (clean_ref must have issues == []).

Run once (needs fast-simplification, not a runtime dependency):
  uv run --no-project --with trimesh --with numpy --with scipy --with networkx --with fast-simplification \
      python scripts/build_bunny_asset.py <path/to/bun_zipper.ply> app/assets/stanford_bunny.obj
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import trimesh

TARGET_FACES = 8000
TARGET_EXTENT = 1.6


def cap_holes(mesh: trimesh.Trimesh) -> trimesh.Trimesh:
    faces = mesh.faces
    directed = np.vstack([faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]])
    key = np.sort(directed, axis=1)
    _, inv, counts = np.unique(key, axis=0, return_inverse=True, return_counts=True)
    boundary = directed[counts[inv.ravel()] == 1]
    loops = trimesh.graph.connected_components(boundary, min_len=3)

    verts = [mesh.vertices]
    new_faces = [faces]
    next_idx = len(mesh.vertices)
    for loop in loops:
        loop_set = set(int(i) for i in loop)
        loop_edges = boundary[np.isin(boundary[:, 0], list(loop_set))]
        centroid = mesh.vertices[list(loop_set)].mean(axis=0)
        verts.append(centroid[None, :])
        # boundary edge a->b belongs to an existing face; the cap face must traverse it as b->a
        new_faces.append(np.column_stack([loop_edges[:, 1], loop_edges[:, 0], np.full(len(loop_edges), next_idx)]))
        next_idx += 1
    print(f"capped {len(loops)} holes")
    return trimesh.Trimesh(np.vstack(verts), np.vstack(new_faces), process=False)


def main(src: str, dst: str) -> None:
    mesh = trimesh.load(src, process=False, force="mesh")
    mesh = cap_holes(mesh)
    mesh.merge_vertices()
    print("after cap: watertight", mesh.is_watertight, "faces", len(mesh.faces))

    mesh = mesh.simplify_quadric_decimation(face_count=TARGET_FACES)
    mesh = trimesh.Trimesh(mesh.vertices, mesh.faces, process=True)
    bodies = mesh.split(only_watertight=False)
    mesh = max(bodies, key=lambda b: len(b.faces))
    mesh.update_faces(mesh.nondegenerate_faces())
    mesh.update_faces(mesh.unique_faces())
    mesh.remove_unreferenced_vertices()
    trimesh.repair.fix_normals(mesh, multibody=False)
    if mesh.volume < 0:
        mesh.invert()

    mesh.apply_translation(-mesh.bounds.mean(axis=0))
    mesh.apply_scale(TARGET_EXTENT / float(np.max(mesh.extents)))

    edges = mesh.edges_sorted
    _, counts = np.unique(edges, axis=0, return_counts=True)
    report = {
        "vertices": len(mesh.vertices),
        "faces": len(mesh.faces),
        "watertight": mesh.is_watertight,
        "winding_consistent": mesh.is_winding_consistent,
        "volume_positive": mesh.volume > 0,
        "boundary_edges": int((counts == 1).sum()),
        "non_manifold_edges": int((counts >= 3).sum()),
        "bodies": len(bodies),
        "extents": [round(float(x), 4) for x in mesh.extents],
    }
    print(report)
    if not (report["watertight"] and report["winding_consistent"] and report["volume_positive"]
            and report["non_manifold_edges"] == 0):
        sys.exit("asset is not clean; aborting")

    lines = [
        "# Stanford Bunny - Stanford University Computer Graphics Laboratory",
        "# Source: https://graphics.stanford.edu/data/3Dscanrep/ (bun_zipper.ply)",
        "# Processed for MeshMedic AI demo: holes capped, decimated, centered, scaled. See scripts/build_bunny_asset.py",
    ]
    lines += [f"v {v[0]:.6f} {v[1]:.6f} {v[2]:.6f}" for v in mesh.vertices]
    lines += [f"f {a + 1} {b + 1} {c + 1}" for a, b, c in mesh.faces]
    Path(dst).parent.mkdir(parents=True, exist_ok=True)
    Path(dst).write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("wrote", dst, Path(dst).stat().st_size, "bytes")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
