
## Second round
Another reviewer and you judged these findings without seeing each other, and one of you would report them and the other would not.
Each item of `findings.json` now holds `your_verdict` and `other_verdicts`. Judge each finding once more:
1. Name the one fact, or the one reading of a text, on which the two results depend. Often a verdict misses a case the other one ran,
   or rests on a sentence or test that says something narrower than claimed.
2. Settle it yourself. Run the variant that shows who is right, and open every file, line and test that either verdict names. Neither
   verdict is evidence: not yours because it is yours, not the other because it sounds sure.
3. When you part on what the author accepted and no text settles it, ask: if the author had seen the output of this script before the
   merge, would they have changed the code, or merged it as it is? Choosing a mechanism is not accepting everything that follows from it.
Change your answer only for a reason that you can name, and then change it without hesitation, in either direction. Reporting something
false and holding back something true remain failures of the same size.
Output: the same `verdicts.json` with one complete verdict per item. `reason` begins with the fact that decided it.
