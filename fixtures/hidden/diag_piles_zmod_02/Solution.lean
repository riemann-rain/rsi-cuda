-- lean_check: verifier_and_direct (reference proof, hidden from routers; the Lean workflow sends its steps through LeanVerifier and compiles this file directly)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem diag_piles_zmod_02 (n : ℕ) (x y : ZMod 7) :
    ((fun p : ZMod 7 × ZMod 7 => (p.1 + 3, p.2 - 3))^[n] (x, y)).1 +
      ((fun p : ZMod 7 × ZMod 7 => (p.1 + 3, p.2 - 3))^[n] (x, y)).2 = x + y := by
  -- @step:inv_intro
  have hstep : ∀ y : ZMod 7 × ZMod 7, (fun p : ZMod 7 × ZMod 7 => p.1 + p.2) ((fun p : ZMod 7 × ZMod 7 => (p.1 + 3, p.2 - 3)) y) = (fun p : ZMod 7 × ZMod 7 => p.1 + p.2) y := by
    -- @step:inv_step
    intro y; dsimp only; ring
  -- @step:inv_conclude
  exact RsiLean.inv_iterate (fun p : ZMod 7 × ZMod 7 => (p.1 + 3, p.2 - 3)) (fun p : ZMod 7 × ZMod 7 => p.1 + p.2) hstep n (x, y)

end RsiLean.Fixture
