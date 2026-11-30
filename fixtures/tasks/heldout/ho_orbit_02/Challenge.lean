-- lean_check: none (challenge statement with a hole for the proof; the Lean workflow compiles the statement with the task's reference proof, never this file)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

def rot4 (v : ℤ × ℤ × ℤ × ℤ) : ℤ × ℤ × ℤ × ℤ :=
  (v.2.1, v.2.2.1, v.2.2.2, v.1)

theorem ho_orbit_02 (n : ℕ) (v : ℤ × ℤ × ℤ × ℤ) :
    (rot4^[n] v).1 + (rot4^[n] v).2.1 + (rot4^[n] v).2.2.1 + (rot4^[n] v).2.2.2 =
      v.1 + v.2.1 + v.2.2.1 + v.2.2.2 := by
  sorry

end RsiLean.Fixture
