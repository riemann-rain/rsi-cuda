-- lean_check: verifier_and_direct (reference proof, hidden from routers; the Lean workflow sends its steps through LeanVerifier and compiles this file directly)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem diag_affine_01 (n x : ℕ) :
    ((fun y : ℕ => y + 14)^[n] x) % 7 = x % 7 := by
  -- @step:inv_intro
  have hstep : ∀ y : ℕ, (fun y : ℕ => y % 7) ((fun y : ℕ => y + 14) y) = (fun y : ℕ => y % 7) y := by
    -- @step:inv_step
    intro y; dsimp only; omega
  -- @step:inv_conclude
  exact RsiLean.inv_iterate (fun y : ℕ => y + 14) (fun y : ℕ => y % 7) hstep n x

end RsiLean.Fixture
