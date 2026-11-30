-- lean_check: verifier_and_direct (reference proof, hidden from routers; the Lean workflow sends its steps through LeanVerifier and compiles this file directly)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem diag_piles_zmod_01 (n : ℕ) (x y : ZMod 5) :
    ((fun p : ZMod 5 × ZMod 5 => (p.1 + 2, p.2 - 2))^[n] (x, y)).1 +
      ((fun p : ZMod 5 × ZMod 5 => (p.1 + 2, p.2 - 2))^[n] (x, y)).2 = x + y := by
  -- @step:inv_intro
  have hstep : ∀ y : ZMod 5 × ZMod 5, (fun p : ZMod 5 × ZMod 5 => p.1 + p.2) ((fun p : ZMod 5 × ZMod 5 => (p.1 + 2, p.2 - 2)) y) = (fun p : ZMod 5 × ZMod 5 => p.1 + p.2) y := by
    -- @step:inv_step
    intro y; dsimp only; ring
  -- @step:inv_conclude
  exact RsiLean.inv_iterate (fun p : ZMod 5 × ZMod 5 => (p.1 + 2, p.2 - 2)) (fun p : ZMod 5 × ZMod 5 => p.1 + p.2) hstep n (x, y)

end RsiLean.Fixture
