"""One-click defect sample .obj generators (PRD Section 1 & 7, meshmedic-contract C-11).

All three samples are derived deterministically from the Stanford Bunny
(Stanford University Computer Graphics Laboratory, https://graphics.stanford.edu/data/3Dscanrep/),
pre-cleaned into app/assets/stanford_bunny.obj by scripts/build_bunny_asset.py:
  1. inverted_dup : Closed bunny with inverted face normals + duplicate vertices
  2. hole_scale   : Bunny with clean triangular holes (non-watertight) + out-of-range scale (>100)
  3. clean_ref    : The cleaned watertight bunny itself, with zero detected issues
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np
import trimesh

BUNNY_ASSET = Path(__file__).resolve().parent / "assets" / "stanford_bunny.obj"
BUNNY_CREDIT = "Stanford Bunny — Stanford University Computer Graphics Laboratory"


@lru_cache(maxsize=1)
def _bunny_arrays() -> tuple[np.ndarray, np.ndarray]:
    """Load the cleaned bunny once (watertight, outward winding, centered, max extent 1.6)."""
    mesh = trimesh.load(BUNNY_ASSET, file_type="obj", process=False, force="mesh")
    verts = np.asarray(mesh.vertices, dtype=np.float64)
    faces = np.asarray(mesh.faces, dtype=np.int64)
    verts.setflags(write=False)
    faces.setflags(write=False)
    return verts, faces


@dataclass(frozen=True)
class SampleSpec:
    key: str
    label: str
    filename: str
    description: str


SAMPLES: dict[str, SampleSpec] = {
    "inverted_dup": SampleSpec(
        key="inverted_dup",
        label="① 노멀 반전 + 중복 버텍스",
        filename="bunny_01_inverted_normals_dup_verts.obj",
        description="스탠퍼드 바니: 일부 면의 와인딩(노멀)이 뒤집히고 버텍스가 중복 분리된 결함 샘플",
    ),
    "hole_scale": SampleSpec(
        key="hole_scale",
        label="② 구멍 + 스케일 이탈",
        filename="bunny_02_hole_out_of_scale.obj",
        description="스탠퍼드 바니: 구멍(Non-watertight)이 있고 바운딩 크기가 100을 초과(약 150)하는 결함 샘플",
    ),
    "clean_ref": SampleSpec(
        key="clean_ref",
        label="③ 정상 레퍼런스",
        filename="bunny_03_clean_reference.obj",
        description="스탠퍼드 바니: 결함이 없는 정상 닫힌 메시 레퍼런스 (issues = [])",
    ),
}


def _mesh_to_obj_bytes(vertices: np.ndarray, faces: np.ndarray, comment: str) -> bytes:
    """Serialize vertices and 0-based triangle faces to clean Wavefront OBJ bytes."""
    lines = [f"# MeshMedic AI Sample: {comment}"]
    for v in vertices:
        lines.append(f"v {v[0]:.6f} {v[1]:.6f} {v[2]:.6f}")
    for f in faces:
        lines.append(f"f {int(f[0]) + 1} {int(f[1]) + 1} {int(f[2]) + 1}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def generate_sample_bytes(sample_key: str) -> tuple[bytes, SampleSpec]:
    """Generate deterministic .obj bytes for one of the three built-in samples."""
    if sample_key not in SAMPLES:
        raise KeyError(f"Unknown sample key: {sample_key}")
    spec = SAMPLES[sample_key]

    base_verts, base_faces = _bunny_arrays()

    if sample_key == "inverted_dup":
        # Unshare vertices on every face (duplicate_vertices > 0) and flip winding on every
        # third face (inverted_normals > 0). Geometry stays closed once vertices are merged.
        tri = base_verts[base_faces].reshape(-1, 3)
        idx = np.arange(len(tri), dtype=np.int64).reshape(-1, 3)
        flip = np.arange(len(idx)) % 3 == 0
        idx[flip] = idx[flip][:, [0, 2, 1]]
        obj_bytes = _mesh_to_obj_bytes(tri, idx, f"{BUNNY_CREDIT} | Inverted Normals + Duplicate Vertices")
        return obj_bytes, spec

    if sample_key == "hole_scale":
        # Bunny scaled to max extent ~150 (> SCALE_MAX=100), with two single-triangle holes
        # far apart from each other so fill_holes can close both.
        verts = base_verts * (150.0 / 1.6)
        drop = _two_isolated_faces(base_faces)
        kept = np.delete(base_faces, drop, axis=0)
        # Re-center on remaining bounds so ORIGIN_OFFSET is not triggered
        used = verts[np.unique(kept)]
        verts = verts - (used.min(axis=0) + used.max(axis=0)) / 2.0
        obj_bytes = _mesh_to_obj_bytes(verts, kept, f"{BUNNY_CREDIT} | Holes (Non-Watertight) + Scale Out of Range")
        return obj_bytes, spec

    # clean_ref: the cleaned bunny as-is
    obj_bytes = _mesh_to_obj_bytes(base_verts, base_faces, f"{BUNNY_CREDIT} | Clean Watertight Reference")
    return obj_bytes, spec


def _two_isolated_faces(faces: np.ndarray) -> list[int]:
    """Pick two faces sharing no vertex (deterministic) so each removal leaves a simple triangular hole."""
    first = 0
    used = set(int(v) for v in faces[first])
    for i in range(len(faces) // 2, len(faces)):
        if not used.intersection(int(v) for v in faces[i]):
            return [first, i]
    raise RuntimeError("could not find two vertex-disjoint faces")


def generate_extreme_scale_bytes() -> bytes:
    """Helper for evaluation scenario E4: extreme scale mesh (max extent ~ 50,000)."""
    base = trimesh.creation.icosphere(subdivisions=1, radius=25000.0)
    base.apply_translation(-base.bounds.mean(axis=0))
    if base.volume < 0:
        base.invert()
    return _mesh_to_obj_bytes(base.vertices, base.faces, "Extreme Scale Mesh (E4)")


def generate_large_hole_bytes() -> bytes:
    """Helper for testing supplement rounds: mesh with a large multi-face hole that fill_holes cannot fully close."""
    base = trimesh.creation.icosphere(subdivisions=2, radius=1.0)
    base.apply_translation(-base.bounds.mean(axis=0))
    if base.volume < 0:
        base.invert()
    # Remove all faces whose centroid z > 0.35 (creates a big open cap)
    centroids = base.triangles_center
    kept = base.faces[centroids[:, 2] <= 0.35]
    # Compact unused vertices cleanly
    used_idx, inverse = np.unique(kept, return_inverse=True)
    new_verts = base.vertices[used_idx]
    new_faces = inverse.reshape(-1, 3)
    new_verts = new_verts - (new_verts.min(axis=0) + new_verts.max(axis=0)) / 2.0
    return _mesh_to_obj_bytes(new_verts, new_faces, "Large Open Hole Mesh")


def generate_broken_text_bytes() -> bytes:
    """Helper for evaluation scenario E5: corrupted non-OBJ text file."""
    return (
        b"THIS IS NOT A VALID WAVEFRONT OBJ FILE\n"
        b"corrupted_header ::: $$$ @@@\n"
        b"v not_a_number nan xyz\n"
        b"f broken face indices\n"
    )
