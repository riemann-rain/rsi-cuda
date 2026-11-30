-- lean_check: direct_only (reference proof, hidden from routers; outside the fixed-menu path of LeanVerifier, so the Lean workflow only compiles this file directly)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem ho_norm_02 (n : ℕ) (x y : ℤ) :
    ((fun p : ℤ × ℤ => (9 * p.1 + 20 * p.2, 4 * p.1 + 9 * p.2))^[n] (x, y)).1 ^ 2 -
      5 * ((fun p : ℤ × ℤ => (9 * p.1 + 20 * p.2, 4 * p.1 + 9 * p.2))^[n] (x, y)).2 ^ 2 =
      x ^ 2 - 5 * y ^ 2 := by
  -- @step:inv_intro
  have hstep : ∀ y : ℤ × ℤ, (fun p : ℤ × ℤ => p.1 ^ 2 - 5 * p.2 ^ 2) ((fun p : ℤ × ℤ => (9 * p.1 + 20 * p.2, 4 * p.1 + 9 * p.2)) y) = (fun p : ℤ × ℤ => p.1 ^ 2 - 5 * p.2 ^ 2) y := by
    -- @step:inv_step
    intro y; dsimp only; ring
  -- @step:inv_conclude
  exact RsiLean.inv_iterate (fun p : ℤ × ℤ => (9 * p.1 + 20 * p.2, 4 * p.1 + 9 * p.2)) (fun p : ℤ × ℤ => p.1 ^ 2 - 5 * p.2 ^ 2) hstep n (x, y)

end RsiLean.Fixture
