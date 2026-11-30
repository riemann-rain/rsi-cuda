-- lean_check: verifier_and_direct (reference proof, hidden from routers; the Lean workflow sends its steps through LeanVerifier and compiles this file directly)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem tr_affine_03 (n x : ℕ) :
    ((fun y : ℕ => y + 12)^[n] x) % 4 = x % 4 := by
  -- @step:inv_intro
  have hstep : ∀ y : ℕ, (fun y : ℕ => y % 4) ((fun y : ℕ => y + 12) y) = (fun y : ℕ => y % 4) y := by
    -- @step:inv_step
    intro y; dsimp only; omega
  -- @step:inv_conclude
  exact RsiLean.inv_iterate (fun y : ℕ => y + 12) (fun y : ℕ => y % 4) hstep n x

end RsiLean.Fixture
