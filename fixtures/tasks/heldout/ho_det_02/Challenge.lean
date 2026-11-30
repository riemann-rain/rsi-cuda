-- lean_check: none (challenge statement with a hole for the proof; the Lean workflow compiles the statement with the task's reference proof, never this file)
import Mathlib
import RsiLean.Common

namespace RsiLean.Fixture

theorem ho_det_02 (k a b c d : ℤ) : (k * a) * (k * d) - (k * b) * (k * c) = k ^ 2 * (a * d - b * c) := by
  sorry

end RsiLean.Fixture
