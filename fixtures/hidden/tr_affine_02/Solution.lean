-- lean_check: verifier_and_direct (reference proof, hidden from routers; the Lean workflow sends its steps through LeanVerifier and compiles this file directly)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem tr_affine_02 (n x : ℕ) :
    ((fun y : ℕ => y + 10)^[n] x) % 5 = x % 5 := by
  -- @step:inv_intro
  have hstep : ∀ y : ℕ, (fun y : ℕ => y % 5) ((fun y : ℕ => y + 10) y) = (fun y : ℕ => y % 5) y := by
    -- @step:inv_step
    intro y; dsimp only; omega
  -- @step:inv_conclude
  exact RsiLean.inv_iterate (fun y : ℕ => y + 10) (fun y : ℕ => y % 5) hstep n x

end RsiLean.Fixture
