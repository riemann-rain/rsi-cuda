-- lean_check: verifier_and_direct (reference proof, hidden from routers; the Lean workflow sends its steps through LeanVerifier and compiles this file directly)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem dev_walk_02 (n : ℕ) (x y : ℤ) :
    ((fun p : ℤ × ℤ => (p.1 + 2, p.2 + 2))^[n] (x, y)).1 -
      ((fun p : ℤ × ℤ => (p.1 + 2, p.2 + 2))^[n] (x, y)).2 = x - y := by
  -- @step:inv_intro
  have hstep : ∀ y : ℤ × ℤ, (fun p : ℤ × ℤ => p.1 - p.2) ((fun p : ℤ × ℤ => (p.1 + 2, p.2 + 2)) y) = (fun p : ℤ × ℤ => p.1 - p.2) y := by
    -- @step:inv_step
    intro y; dsimp only; ring
  -- @step:inv_conclude
  exact RsiLean.inv_iterate (fun p : ℤ × ℤ => (p.1 + 2, p.2 + 2)) (fun p : ℤ × ℤ => p.1 - p.2) hstep n (x, y)

end RsiLean.Fixture
