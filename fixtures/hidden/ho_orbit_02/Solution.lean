-- lean_check: direct_only (reference proof, hidden from routers; outside the fixed-menu path of LeanVerifier, so the Lean workflow only compiles this file directly)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

def rot4 (v : ℤ × ℤ × ℤ × ℤ) : ℤ × ℤ × ℤ × ℤ :=
  (v.2.1, v.2.2.1, v.2.2.2, v.1)

theorem ho_orbit_02 (n : ℕ) (v : ℤ × ℤ × ℤ × ℤ) :
    (rot4^[n] v).1 + (rot4^[n] v).2.1 + (rot4^[n] v).2.2.1 + (rot4^[n] v).2.2.2 =
      v.1 + v.2.1 + v.2.2.1 + v.2.2.2 := by
  -- @step:inv_intro
  have hstep : ∀ y : ℤ × ℤ × ℤ × ℤ, (fun w : ℤ × ℤ × ℤ × ℤ => w.1 + w.2.1 + w.2.2.1 + w.2.2.2) ((rot4) y) = (fun w : ℤ × ℤ × ℤ × ℤ => w.1 + w.2.1 + w.2.2.1 + w.2.2.2) y := by
    -- @step:inv_step
    intro y; simp only [rot4]; ring
  -- @step:inv_conclude
  exact RsiLean.inv_iterate (rot4) (fun w : ℤ × ℤ × ℤ × ℤ => w.1 + w.2.1 + w.2.2.1 + w.2.2.2) hstep n v

end RsiLean.Fixture
