"""Local, rule-based recommendations. Nothing here uses AI or the network.

facts     gathers what is known, and how well it is known
checks    many small independent rules, each producing findings with their evidence
patterns  cautious statistics about what tends to go together
arbiter   turns findings into at most three suggestions: safety first, no contradictions, no nagging
"""
