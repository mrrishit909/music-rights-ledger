# Evaluation

Everything here is measured on synthetic catalogs generated with seeds the demo does not use (`(101, 102, 103)`), each with a quarter of usage
from a different generator seed. Reproduce with `python -m mr.evaluate` (about three minutes, most of it fingerprinting). The numbers
say how well the methods do against the mess the simulator makes; real usage files are messier in ways this generator does not know,
and real audio is not tone sequences.

## 1. Identity resolution

Lines resolved to a recording. "Exact ISRC" is what a desk gets with no resolution at all. Lines at or above 0.85 confidence
are matched without review; between 0.6 and 0.85 they wait for a person.

| catalog (seed) | lines | exact ISRC | auto-matched | auto precision | precision, title+artist only | for review | review precision | wrong but same work | duplicates found |
|---|---|---|---|---|---|---|---|---|---|
| 101 | 3065 | 54% | 100% | 98.4% | 96.6% | 3 | 67% | 0 | 40 |
| 102 | 3065 | 56% | 100% | 98.2% | 96.0% | 3 | 67% | 18 | 40 |
| 103 | 3065 | 55% | 100% | 98.4% | 96.5% | 4 | 100% | 0 | 40 |

Resolution lifts the matched share from about half to nearly all of the file, at a precision a little under 99%; most of the misses
pick another recording of the same work (a live version of the same title), which pays the right writers and the wrong label. The
generator reuses twenty title words, so identical titles by different artists are common; the artist score is what separates them.
Duplicates are found by exact repetition of a source's line, which is how services repeat them.

## 2. Audio fingerprint

Clips cut from a recording's synthetic audio with white noise added (amplitude 0.1 is about 20 dB below the signal; 0.6 about 4 dB),
matched against the whole catalog. "Confident" applies the rule the API uses: at least 8 aligned votes and twice the runner-up.

| catalog (seed) | clip (s) | noise | correct | correct and confident |
|---|---|---|---|---|
| 101 | 8 | 0.1 | 97% | 93% |
| 101 | 4 | 0.1 | 97% | 87% |
| 101 | 8 | 0.3 | 30% | 23% |
| 101 | 8 | 0.6 | 13% | 13% |
| 102 | 8 | 0.1 | 93% | 87% |
| 102 | 4 | 0.1 | 87% | 80% |
| 102 | 8 | 0.3 | 33% | 23% |
| 102 | 8 | 0.6 | 23% | 23% |
| 103 | 8 | 0.1 | 97% | 90% |
| 103 | 4 | 0.1 | 90% | 80% |
| 103 | 8 | 0.3 | 23% | 17% |
| 103 | 8 | 0.6 | 10% | 7% |

Clean clips match; noisy ones do not. A landmark fingerprint on real music survives far more noise than this because real spectra are
dense and peaks are strong; these tone sequences have a handful of harmonics per note, and noise peaks reach them quickly. The method
is the standard one and is labelled a demonstration on synthetic audio, not an audio product.

## 3. Royalty split and the conflict check

The split must conserve the pools (every dollar of a pool lands on a party, in recoupment, on hold or unclaimed); recoupment should be
non-zero where contracts carry advances; an injected overlapping claim should be found.

| catalog (seed) | pool total ($) | entries total ($) | recouped ($) | injected overlaps found |
|---|---|---|---|---|
| 101 | 20461.36 | 20461.4 | 1932 | 20/20 |
| 102 | 20329.15 | 20329.15 | 2040 | 20/20 |
| 103 | 20260.92 | 20260.99 | 2022 | 20/20 |

Conservation holds to the cent. The consistency check is arithmetic: shares in force for a territory and date summing to one, sampled
on three dates; a window that opens and closes between the sample dates would be missed, and the API's check runs on every claim
registration, so in practice each claim is tested as it arrives.

## 4. What is not measured

- Real usage formats (DDEX DSR, CWR), real identifiers with their own errors, or currency conversion.
- The anomaly detector beyond the generated spike and duplicates.
- Dispute resolution: a person closes disputes; the system only holds and releases.
