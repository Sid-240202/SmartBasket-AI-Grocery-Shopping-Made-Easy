"""Evaluation cases and benchmark question templates."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Case:
    question: str
    products: tuple[str, ...]
    reference: str


CASES = (
    Case("Which brand carries 10 kg atta?", ("Chapati Atta",), "Aashirvaad lists 10 kg Chapati Atta."),
    Case("What sizes of extra hot chilli powder are listed?", ("Chilli Powder",),
         "Aekshea Chilli Powder comes in 100 g, 400 g and 1 kg packs."),
    Case("What pairs with chana dal?", ("Chana Dal",),
         "Cumin seeds (jeera), ghee and turmeric powder."),
    Case("Which spice blend is described as authentic?", ("Garam Masala",),
         "Aekshea Garam Masala is described as an authentic blend."),
    Case("Which biscuits made from gram flour go with tea?", ("Besan Cookies",),
         "Aekshea Besan Cookies pair with masala chai."),
    Case("Which spices come in 400 g packs?", ("Chilli Powder", "Garam Masala"),
         "Chilli Powder and Garam Masala both come in 400 g packs."),
    Case("Which products list coriander powder as a pairing?", ("Chilli Powder", "Garam Masala"),
         "Chilli Powder and Garam Masala both list coriander powder."),
    Case("Which split peas are sold in a 2 kg bag?", ("Chana Dal",),
         "Aekshea Chana Dal is listed in a 2 kg pack."),
)


FAMILY_QUESTION = "Which entries belong to the {family} group?"
ATTRIBUTE_QUESTIONS = (
    "Which {f} entries list “{a}”?",
    "Find “{a}” options in the {f} group.",
    "Under {f}, what is labeled “{a}”?",
)

FACT_CHECK_PROMPT = """Evaluate the claim against the supplied evidence.
Claim: {claim}
Evidence: {evidence}
Choose one verdict: TRUE, FALSE, PARTIALLY TRUE, UNVERIFIABLE (insufficient evidence)
or OUTDATED (previously true). Give High, Medium or Low confidence, a two- to
three-line explanation, and a brief summary of the key evidence. Be concise and
factual. Only address genuine fact-checking questions and skip pleasantries."""

FACT_CHECK_EXAMPLE = "The Eiffel Tower is located in Berlin."
