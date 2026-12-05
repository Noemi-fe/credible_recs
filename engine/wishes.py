"""The words that define the product a request names, and whether a product matches them (E5, 1 Dec 2026).

Noemi's rule of 1 Dec 2026 (docs/end-state-2026-11-30/her-rule-2026-12-01.md): "I'm meaning exactly leather wallet, I
don't mean wallet." A request's material, form, size and power words (its wishes: "leather", "micellar", "king size",
"cordless") define the product. They are read from the short table below, never become a kind of their own, and an
answer shows only what matches them (engine.answer.write_answer), saying so in one plain line (wish_note).

A product matches by what it is, never by what Reddit says of it: its name as the answer shows it, the links it shows
(price, page, picture, range: their words), and the maker's page as researched (data/product_pages.json's notes, a
brand line's names). A word that says the product is something else ("aluminium" in the link of a wallet shown for
"leather wallet", "PTFE" for a non-toxic pan) rules it out; for a material, a form or a fixed meaning an unknown counts
as not matching too (strict), so only what is confirmed is shown; since M1 (1 Dec 2026) so does a power ("cordless",
"handheld"). A size or a part ("king size", "with a straw lid") is often no part of a name: only a product said to be
otherwise is left out. A wish the kind's own
name holds ("cast iron" in a cast iron skillet answer) is checked the same loose way and never said back: the title
says it.

Chosen by Claude within her rule (the E5 brief, 1 Dec 2026), reported to Noemi; the wording visitors see was approved
by Noemi on 2 Dec 2026 (3a to 3d: the wish line, the title as asked, the reading notice, no question where a product is
named). A few makers whose every product of a kind has a wish, as their own pages say (all of
Icebreaker's and Smartwool's clothing is merino, every Hydro Flask bottle is stainless steel), count as its name saying
so: MAKERS below, short on purpose.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Collection, Iterable, Mapping

MATERIAL, FORM, SIZE, POWER, MEANING, PART = "material", "form", "size", "power", "meaning", "part"
# An unknown counts as not matching. Since M1 (1 Dec 2026, decided by the coordinator for the merge of E5 and r5) a
# power too: "cordless stick vacuum" had shown corded Miele, SEBO and Henry vacuums, whose names say nothing of a cord.
STRICT_GROUPS = (MATERIAL, FORM, POWER, MEANING)

# Words around a wish that make it no wish of the product: it is what the product is for, cleans or goes on ("a cutting
# board for leather", "polish for stainless steel", "a kettle for a glass top stove"). A part's words come after "with"
# (PART_SAID). Sizes say what the product is for in these words too ("a duvet for a double bed"), so they still count.
_OBJECT_WORDS = frozenset({"for", "on", "onto", "to", "against", "into", "with", "without", "fits", "fit", "suits"})
# Words right before a wish that make it the product's after all ("a wallet in leather", "made from bamboo").
_MADE_OF = re.compile(r"(?:\bin|\bmade\s+(?:of|from|with|in)|\bfrom|\bof)\s+(?:(?:real|pure|solid|genuine|100%|100 %)\s+)?$")
# Words that end the name a wish is part of: a wish just before one of them is the product's own word ("wine glass",
# "a glass set"), never a wish of it.
_ENDS_A_NAME = frozenset({
    "for", "with", "without", "to", "that", "which", "who", "under", "below", "over", "around", "about", "from", "in",
    "on", "at", "by", "not", "like", "than", "and", "or", "vs", "versus", "please", "pls", "uk", "us", "usa", "under",
    "set", "sets", "pack", "packs", "kit", "kits", "bundle", "bundles", "collection", "range", "line", "brand",
    "brands", "recommendations", "recommendation", "recs", "rec", "ideas", "advice", "options", "suggestions", "is",
    "are", "i", "my", "me", "best", "good", "cheap", "need", "needed", "wanted", "help"})
# Words right after a material that make it what the product cares for, never what it is made of ("leather conditioner",
# "wool wash", "stainless steel cleaner").
_CARE_WORDS = frozenset({
    "conditioner", "conditioners", "cleaner", "cleaners", "polish", "polishes", "wax", "waxes", "balm", "balms", "wash",
    "washes", "shampoo", "shampoos", "protector", "protectors", "protection", "spray", "sprays", "dye", "dyes", "paint",
    "paints", "glue", "glues", "care", "restorer", "restorers", "soap", "soaps", "wipes", "detergent", "detergents",
    "treatment", "treatments", "repair", "stain", "stains", "sealant", "sealants", "cream", "creams", "waterproofing",
    "proofer", "softener", "softeners", "remover", "removers", "descaler", "seasoning", "primer", "primers", "filler",
    "fillers", "sealer", "sealers", "varnish", "varnishes", "stripper", "strippers"})
_CLAUSE_ENDS = re.compile(r"[,;.!?()]|\s-\s|\s–\s|\s—\s")


# What shows a product is cordless (PW, 2 Dec 2026, the coordinator's rule 3 after review 1202): its words for a battery
# (not "no battery", "battery-free"), a volt rating from 14 to 89 V ("18V", "20V MAX", "40 volt"; not 12V, nor mains'
# 230V), Milwaukee's M18 and M12 and DeWalt's XR, all as plain as "cordless" or "rechargeable".
_CORDLESS_SHOWS = (r"cordless|rechargeable|(?<!no )(?<!without )(?<!non )(?<!non-)\bbatter(?:y|ies)\b(?![- ]free|[- ]less)"
                   r"|(?<![\d.])(?:1[4-9]|[2-8]\d)(?:\.\d)? ?-?(?:v|volts?)\b|\bm1[28]\b|\bxr\b")
# Kinds that are handheld by nature (P-5): a request for a "handheld" one asks for the kind itself.
HANDHELD_KINDS = ("hand mixer", "immersion blender", "stick blender", "hand blender")
# Words in a note that make it a note about several ranges, not one product's power (P-2).
_MIXED_POWER = re.compile(r"\bcorded\b|\bmains\b|plug[- ]in|\bwired\b|\bpetrol\b|\bgas[- ]powered\b|\bdiesel\b")


@dataclass(frozen=True)
class Rule:
    """One wish of the table: how a request says it and how a product shows it (regular expressions, small letters)."""
    name: str  # as said back: "leather", "stainless steel", "king size"
    group: str
    said: str  # the request's words for it
    shows: str  # a product's words that show it
    against: str = ""  # a product's words that say it is something else (its name, its link)
    never: tuple[tuple[str, str], ...] = ()  # (words, excuse): anywhere about a product, they rule it out
    kinds: tuple[str, ...] = ()  # only for these product types (empty: any kind)
    not_after: str = ""  # words right before the wish that make it none ("faux leather", "bed linen")
    not_before: str = ""  # words right after the wish that make it none ("leather cleaner", "cotton wool")
    adjective: str = ""  # how the answer's line says it, when not its name ("wooden")
    titled: str = ""  # the whole name the title gives the product ("micellar water"), when not wish + kind
    meaning: str = ""  # the fixed meaning said back ("non toxic")
    kind_shows: Mapping[tuple[str, ...], str] = field(default_factory=dict)  # more words that show it, per kinds
    # The researched fact that settles it first (data/product_facts.json, as engine/pipeline.py checked it for the
    # request: "pfas_free"): a product whose maker's facts confirm it matches, whatever its name's words.
    fact: str = ""


@dataclass(frozen=True)
class Wish:
    """One wish of a request, as read for its product type."""
    name: str
    group: str
    strict: bool  # an unknown counts as not matching
    inherent: bool = False  # the kind's own name says it: checked for what says otherwise only, never said back
    adjective: str = ""
    titled: str = ""
    meaning: str = ""
    fact: str = ""
    shows: str = field(default="", repr=False, compare=False)
    against: str = field(default="", repr=False, compare=False)
    never: tuple[tuple[str, str], ...] = field(default=(), repr=False, compare=False)
    makers: str = field(default="", repr=False, compare=False)
    said: str = field(default="", repr=False, compare=False)  # the request's words for it (a name that says them is plain)
    kind_words: str = field(default="", repr=False, compare=False)  # the kind's own nouns, to read a note against


_LEATHER_CARE = (r"\s+(?:cleaners?|conditioners?|polish|care|balms?|creams?|repair|dyes?|paints?|glue|punch(?:es)?"
                 r"|tools?|working|worker|craft(?:ing|s)?|stitching|needles?|thread|kits?|protectors?|sprays?|wipes?"
                 r"|honey|treatments?|restorers?|feed|oils?)\b")
_PANS = ("frying pan", "saucepan", "wok", "dutch oven", "cookware set", "cast iron skillet", "carbon steel pan",
         "stock pot", "stockpot", "sauté pan", "saute pan", "skillet", "grill pan", "roasting tin", "baking tray",
         "pan", "pans", "pot", "pots", "cookware")
_BEDDING = ("duvet", "duvet cover", "bed sheets", "mattress", "mattress topper", "mattress protector", "pillow",
            "bed frame", "weighted blanket", "silk pillowcase", "electric blanket", "bedspread", "blanket", "throw",
            "quilt", "headboard", "divan", "bed", "pillowcase", "fitted sheet", "bedding")
_BOTTLES = ("water bottle", "travel mug", "flask", "food flask", "tumbler", "kids water bottle", "thermos")
_NON_STICK = (r"\bnon[- ]?stick\b|\bnonstick\b", r"ceramic|sol[- ]?gel|thermolon|\bpfas[- ]?free|\bptfe[- ]?free")
_PTFE = (r"\bptfe\b(?![- ]?free)|\bteflon\b|\bpfoa\b(?![- ]?free)|\bhybrid\b|\bgranite[- ]?(?:coat|effect)"
         r"|\bmarble[- ]?(?:coat|effect)|titanium[- ]?(?:reinforced|coated|coating|infused)", "")
_SYNTHETIC_FIBRES = r"polyester|microfib(?:re|er)|nylon|acrylic|polypropylene|synthetic|viscose|rayon|modal"

RULES: tuple[Rule, ...] = (
    Rule("leather", MATERIAL,
         said=r"(?:(?:full|top)[- ]grain\s+|genuine\s+|real\s+|italian\s+|vegetable[- ]tanned\s+|veg[- ]tan\s+)?leather",
         shows=r"leather|full[- ]?grain|top[- ]?grain|cordovan|horween|vachetta|nappa|nubuck|suede",
         against=r"alumini?um|cardprotector|card[- ]protector|carbon[- ]?fib(?:re|er)|titanium|nylon|canvas|fabric"
                 r"|polyester|vegan|faux|\bmetal\b|plastic|silicone|tyvek|\bcork\b|dyneema|ripstop|elastic",
         never=((r"(?:faux|vegan|\bpu|fake|imitation|synthetic|bonded|plant[- ]based|apple|cactus|mushroom)[- ]leather"
                 r"|leatherette|pleather|leather[- ]?(?:look|effect|like)\b", ""),),
         not_after=r"(?:faux|vegan|pu|fake|imitation|synthetic|bonded|plant|apple|cactus|mushroom|recycled|eco)[- ]",
         not_before=_LEATHER_CARE),
    Rule("suede", MATERIAL, said=r"suede", shows=r"suede",
         against=r"canvas|mesh|synthetic|nylon",
         never=((r"(?:faux|vegan|micro)[- ]?suede|suedette|suede[- ]?(?:effect|look|like)\b", ""),),
         not_after=r"(?:faux|vegan|micro)[- ]?", not_before=_LEATHER_CARE),
    Rule("merino", MATERIAL, said=r"merino(?:[- ]wool)?", shows=r"merino",
         against=r"synthetic|polyester|polypropylene|nylon(?![- ]blend)|\bcotton|acrylic|bamboo|heattech|capilene"
                 r"|alpaca|cashmere|\bpoly\b|fleece",
         never=((r"merino[- ]?(?:like|feel|look)\b", ""),)),
    Rule("wool", MATERIAL, said=r"wool(?:len)?",
         shows=r"wool|merino|lambswool|cashmere|alpaca|shetland|tweed|loden|mohair",
         against=r"acrylic|polyester|synthetic|fleece|\bcotton|nylon(?![- ]blend)|polypropylene",
         never=((r"wool[- ]?(?:look|effect|feel|like)\b|faux[- ]wool|vegan[- ]wool", ""),),
         not_after=r"(?:steel|cotton|merino|lambs|glass|mineral|rock|wire|faux|vegan)[- ]?",
         not_before=r"\s+(?:wash|detergent|wool)\b"),
    Rule("cashmere", MATERIAL, said=r"cashmere", shows=r"cashmere",
         against=r"acrylic|polyester|merino|lambswool|\bcotton|viscose",
         never=((r"cashmere[- ]?(?:feel|touch|like|soft)\b", ""),)),
    Rule("bamboo", MATERIAL, said=r"bamboo", shows=r"bamboo",
         against=r"plastic|maple|walnut|\boak\b|teak|acacia|beech|cherry|rubber|composite|\bglass|linen|\bflax|\bcotton"
                 r"|percale|sateen|flannel|silk|tencel|lyocell|eucalyptus|stainless|steel|\bmetal\b|" + _SYNTHETIC_FIBRES,
         not_before=r"\s+(?:plants?|shoots?|charcoal)\b"),
    Rule("linen", MATERIAL, said=r"linen",
         shows=r"(?<!bed )(?<!table )\blinen\b|\bflax\b",
         against=r"\bcotton|percale|sateen|bamboo|silk|jersey|flannel|tencel|lyocell|eucalyptus|satin|" + _SYNTHETIC_FIBRES,
         not_after=r"(?:bed|table|kitchen|bath|hotel|household|baby|cot|nursery|hospital)\s+",
         not_before=r"\s+(?:spray|cupboards?|closets?|baskets?|bins?|hampers?|press|chests?|water|mists?|bags?)\b"),
    Rule("cotton", MATERIAL, said=r"(?:organic\s+|egyptian\s+|pima\s+|supima\s+)?cotton",
         shows=r"\bcotton|percale|\bpima\b|supima",
         against=r"linen|\bflax|bamboo|silk|tencel|lyocell|satin|" + _SYNTHETIC_FIBRES,
         not_before=r"\s*(?:wool|buds?|pads?|rounds?|swabs?|balls?|candy|reel)\b"),
    Rule("silk", MATERIAL, said=r"(?:mulberry\s+|pure\s+|real\s+)?silk", shows=r"\bsilk\b|mulberry",
         against=r"satin|\bcotton|bamboo|tencel|lyocell|" + _SYNTHETIC_FIBRES,
         never=((r"silk[- ]?(?:like|feel|touch|effect)\b|faux[- ]silk|vegan[- ]silk|silky|artificial[- ]silk"
                 r"|silk[- ]?(?:protein|amino|peptide)", ""),),
         not_before=r"\s+(?:proteins?|aminos?|peptides?|screen|press|road|flowers?|plants?|paint|ties?|thread|touch"
                    r"|finish)\b"),
    Rule("glass", MATERIAL, said=r"glass", shows=r"\bglass|borosilicate|pyrex",
         against=r"plastic|stainless|steel|silicone|\bmetal\b|tritan|acrylic|alumini?um|ceramic|bamboo|\bwood",
         not_after=r"(?:magnifying|stained|sea|fibre|fiber|tempered)\s+",
         not_before=r"[\s-]+(?:cleaners?|cutters?|cutting|polish|screen|protectors?|frosting|film|paint|repair|doors?"
                    r"|top|tops|hobs?|cooktops?|blocks?|beads?|marbles?|jar opener|fibre|fiber)\b"),
    Rule("stainless steel", MATERIAL, said=r"stainless(?:[- ]steel)?",
         shows=r"stainless|18/8|18/10|18[- ]8\b|18[- ]10\b",
         against=r"plastic|tritan|nalgene|\bglass|alumini?um|silicone|bamboo|copper|ceramic|non[- ]?stick|cast[- ]?iron"
                 r"|carbon[- ]steel",
         not_before=r"\s+(?:cleaners?|polish|wipes?|sprays?|scrubbers?|scourers?)\b",
         kind_shows={_BOTTLES: r"insulated|vacuum",
                     _PANS: r"tri[- ]?ply|\b[357][- ]?ply\b|multi[- ]?(?:ply|clad)"}),  # clad pans are stainless
    Rule("cast iron", MATERIAL, said=r"cast[- ]iron", shows=r"cast[- ]?iron",
         against=r"carbon[- ]steel|stainless|alumini?um|non[- ]?stick|nonstick|ceramic(?! enamel)|copper|teflon|ptfe",
         not_before=r"\s+(?:cleaners?|scrubbers?|chain ?mail|chainmail|conditioners?|seasoning|oil|wax|soap"
                    r"|brush(?:es)?)\b"),
    Rule("carbon steel", MATERIAL, said=r"carbon[- ]steel",
         shows=r"carbon[- ]steel|blue[- ]steel|black[- ]steel|mineral[- ]b\b",
         against=r"cast[- ]?iron|stainless|non[- ]?stick|nonstick|alumini?um|ceramic",
         never=(_NON_STICK,)),
    Rule("copper", MATERIAL, said=r"copper", shows=r"copper",
         against=r"stainless(?! lined)|alumini?um|non[- ]?stick|cast[- ]?iron",
         not_before=r"\s+(?:cleaners?|polish|tape|pipes?|wire|fittings?|bracelets?|bottomed)\b"),
    Rule("enamel", MATERIAL, said=r"enamel(?:l?ed)?", shows=r"enamel", adjective="enamelled",
         against=r"stainless|non[- ]?stick|nonstick",
         not_before=r"\s+(?:paint|pins?|mugs? paint)\b"),
    Rule("ceramic", MATERIAL, said=r"ceramic", shows=r"ceramic|greenpan|caraway|always pan|our place|xtrema",
         against=r"stainless|cast[- ]?iron|carbon[- ]steel|hexclad",
         never=(_PTFE,),
         not_before=r"\s+(?:hobs?|cooktops?|heaters?|tiles?|honing|rods?|coated)\b"),
    Rule("titanium", MATERIAL, said=r"titanium", shows=r"titanium",
         against=r"stainless|alumini?um",
         never=((r"titanium[- ]?(?:reinforced|coated|coating|infused|ceramic)", ""),)),
    Rule("silicone", MATERIAL, said=r"silicone", shows=r"silicone",
         against=r"plastic|stainless|steel|\bmetal\b|\bglass|\bwood|bamboo|rubber",
         not_before=r"\s+(?:sealants?|caulk|sprays?|lube|lubricants?|removers?|guns?|grease)\b"),
    Rule("beeswax", MATERIAL, said=r"bees[- ]?wax", shows=r"bees[- ]?wax|bee'?s wrap|beeswrap|abeego",
         against=r"vegan|plant[- ]based|soy[- ]wax|candelilla|plastic|cling"),
    Rule("wood", MATERIAL, said=r"(?:solid\s+)?(?:wood(?:en)?|hardwood|timber)", adjective="wooden",
         shows=r"\bwood(?:en)?\b|hardwood|timber|\boak\b|walnut|maple|beech|\bash\b|birch|cherry|teak|acacia|\bpine\b"
               r"|olive ?wood",
         against=r"plastic|\bmetal\b|steel|silicone|rubber|bamboo|composite|\bglass|acrylic|melamine|polyethylene"
                 r"|\bpoly\b",
         never=((r"wood[- ]?(?:effect|look|grain effect|print)\b|faux[- ]wood", ""),),
         not_before=r"\s+(?:glue|stain|filler|polish|oil|burners?|burning|stoves?|chips?|pellets?|chippers?"
                    r"|splitters?|saws?|treatment|varnish|wax|worm|lice|working|workers?|carving|chisels?|planes?"
                    r"|routers?|lathes?|screws?|cleaners?|preserver|dye)\b"),
    Rule("canvas", MATERIAL, said=r"(?:waxed\s+)?canvas", shows=r"canvas|waxed cotton|duck cloth|cotton duck",
         against=r"leather|nylon|polyester|vegan|faux|\bpu\b|saffiano|suede|neoprene",
         not_before=r"\s+(?:prints?|art|paintings?|frames?|boards?|panels?)\b"),
    Rule("cork", MATERIAL, said=r"cork", shows=r"\bcork", against=r"\bpvc|tpe|rubber|plastic",
         not_before=r"\s+(?:screws?|boards?|tiles?)\b"),
    Rule("down", MATERIAL, said=r"(?:goose\s+|duck\s+)?down(?=\s+(?:jackets?|coats?|parkas?|puffers?|vests?|gilets?"
                                r"|sleeping bags?|duvets?|comforters?|pillows?|quilts?|booties|mittens))",
         shows=r"\bdown\b(?![- ]alternative)|goose|\bduck\b|\d{3}[- ]?fill|fill[- ]?power",
         against=r"synthetic|primaloft|thermoball|polyester|microfib(?:re|er)|hollowfib(?:re|er)|coreloft|climashield",
         never=((r"down[- ]alternative|faux[- ]down|synthetic[- ]down|down[- ]free", ""),)),
    Rule("memory foam", MATERIAL, said=r"memory[- ]foam", shows=r"memory[- ]?foam|tempur|visco",
         against=r"\blatex|feather|\bdown\b|spring|sprung|buckwheat|microfib(?:re|er)|hollowfib(?:re|er)",
         kinds=_BEDDING),
    Rule("latex", MATERIAL, said=r"latex", shows=r"latex|dunlop|talalay", kinds=_BEDDING,
         against=r"memory[- ]?foam|spring|sprung|feather|\bdown\b"),
    Rule("micellar", FORM, said=r"micellar", shows=r"micellar|\bh2o\b", kinds=("cleanser",), titled="micellar water",
         against=r"\boil\b|\bbalm\b|\bfoam|\bgel\b|cream[- ]to[- ]foam"),
    Rule("bean to cup", FORM, said=r"bean[- ]to[- ]cup|super[- ]?automatic|fully[- ]automatic",
         shows=r"bean[- ]to[- ]cup|super[- ]?automatic|fully[- ]automatic|automatic (?:espresso|coffee)|\bjura\b"
               r"|magnifica|dinamica|eletta|rivelia|primadonna|lattego|philips (?:1200|2200|3200|4300|5400)"
               r"|melitta|siemens eq|gaggia (?:brera|cadorna|magenta|velasca|anima|naviglio|accademia|babila)"
               r"|miele cm|krups (?:evidence|arabica|sensation)|sage oracle|oracle touch|barista (?:express|pro|touch)",
         against=r"\bmanual\b|\blever\b|\bpods?\b|capsule|nespresso|dolce gusto|tassimo|bambino|gaggia classic"
                 r"|rancilio|silvia|lelit|stovetop|\bmoka\b|aeropress|filter coffee|\bdrip\b|pour[- ]over"
                 r"|french press",
         kinds=("espresso machine", "coffee machine", "coffee maker", "coffee pod machine")),
    Rule("non toxic", MEANING, said=r"non[- ]?toxic|toxi(?:n|c)[- ]?free|without (?:teflon|ptfe|pfas)"
                                    r"|(?:ptfe|pfas|teflon)[- ]free",
         shows=r"stainless|cast[- ]?iron|carbon[- ]steel|blue[- ]steel|black[- ]steel|wrought[- ]iron|enamel"
               r"|ceramic|mineral[- ]b\b|greenpan|caraway|always pan|xtrema",
         never=(_PTFE, _NON_STICK), kinds=_PANS, fact="pfas_free",
         meaning="We read non toxic as no PTFE (Teflon-type) coating: stainless steel, cast iron, carbon steel, "
                 "enamel, ceramic or a coating its maker says is PFAS-free."),
    Rule("cordless", POWER, said=r"cordless|battery[- ]powered|battery[- ]operated",
         shows=_CORDLESS_SHOWS,
         against=r"\bcorded\b|\bmains\b|plug[- ]in|\bwired\b"),
    Rule("handheld", POWER, said=r"hand[- ]?held", shows=r"hand[- ]?held|\bhand ?vac",
         against=r"\bupright\b|\bstick\b|\bcylinder\b|\bcanister\b|\brobot\b|\bbackpack\b|\bfloor[- ]standing\b"),
    Rule("super king size", SIZE, said=r"super[- ]king(?:[- ]size[d]?)?", shows=r"super[- ]?king",
         against=r"\bsingle\b|\bdouble\b|\bqueen\b|\btwin\b|\bcot\b", kinds=_BEDDING),
    Rule("king size", SIZE, said=r"(?<!super )(?<!super-)king(?:[- ]size[d]?)?", shows=r"(?<!super )\bking\b",
         against=r"\bsingle\b|\bdouble\b|\bqueen\b|\btwin\b|\bcot\b|super[- ]?king", kinds=_BEDDING),
    Rule("queen size", SIZE, said=r"queen(?:[- ]size[d]?)?", shows=r"\bqueen\b",
         against=r"\bsingle\b|\bdouble\b|\bking\b|\btwin\b|\bcot\b", kinds=_BEDDING),
    Rule("double", SIZE, said=r"(?:small\s+)?double(?=[- ](?:bed|size|sized|duvet|mattress|sheets?|fitted|topper"
                               r"|bedding|duvet cover|frame|divan|quilt|electric blanket)\b|\s*$)",
         shows=r"\bdouble\b", against=r"\bsingle\b|\bking\b|\bqueen\b|\btwin\b|\bcot\b", kinds=_BEDDING),
    Rule("single", SIZE, said=r"single(?=[- ](?:bed|size|sized|duvet|mattress|sheets?|fitted|topper|bedding"
                               r"|duvet cover|frame|divan|quilt|electric blanket)\b|\s*$)",
         shows=r"\bsingle\b", against=r"\bdouble\b|\bking\b|\bqueen\b|\btwin\b", kinds=_BEDDING),
)

# Makers whose every product of these kinds has the wish, as their own pages say: their name counts as the product's
# name saying it (short on purpose; chosen by Claude, reported to Noemi).
MAKERS: dict[str, tuple[tuple[tuple[str, ...], str], ...]] = {
    "merino": (((), r"icebreaker|smartwool|darn tough|\bdt\b|minus33|woolx|meriwool|\bibex\b|wool&|unbound merino"
                    r"|mons royale"),),
    "wool": (((), r"icebreaker|smartwool|darn tough|\bdt\b|minus33|woolx|meriwool|\bibex\b|wool&"),),
    "stainless steel": ((_BOTTLES, r"hydro ?flask|klean kanteen|\byeti\b|stanley|chilly'?s|s'?well|zojirushi|takeya"
                                   r"|ocean bottle"),),
    "leather": (((), r"saddleback|popov|ashland|tanner goods|mission mercantile|portland leather|galen leather"),),
    "linen": (((), r"linoto|magic linen|piglet in bed|libeco|rough linen"),),
    "bamboo": ((_BEDDING, r"cariloha|ettitude|cozy earth"),),
    "silk": (((), r"(?<!non )(?<!non-)\bslip\b|blissy|lilysilk|fishers finery|mayfairsilk|zimasilk"),),
    "beeswax": (((), r"bee'?s wrap|abeego"),),
    "down": ((("sleeping bag",), r"feathered friends|western mountaineering"),),
    # EGO makes battery products only (its pages say so), so its name says cordless (P-4).
    "cordless": (((), r"\bego\b"),),
}

# A part the product comes with, after "with" ("with bamboo lids", "with a straw lid"): only one said to have another
# kind is left out.
PART_SAID = re.compile(r"\bwith\s+(?:an?\s+|the\s+|some\s+)?(?P<what>bamboo|wooden|wood|glass|stainless steel|steel"
                       r"|silicone|straw|flip[- ]straw)\s+(?P<part>lids?|caps?|tops?)\b")
_PART_SHOWS = {"bamboo": r"bamboo", "wooden": r"\bwood", "wood": r"\bwood", "glass": r"\bglass",
               "stainless steel": r"stainless|\bsteel", "steel": r"\bsteel|stainless", "silicone": r"silicone",
               "straw": r"straw", "flip-straw": r"straw", "flip straw": r"straw"}
_OTHER_LIDS = r"plastic[- ](?:lids?|caps?|tops?)|snap[- ]?lock|clip[- ]?lids?|locking[- ]lids?"
_OTHER_CAPS = r"chug|spout|sport[- ]?cap|loop[- ]?cap|screw[- ]?cap|carry[- ]?cap"


def _plain(text: str) -> str:
    """Small letters, straight apostrophes, single spaces."""
    return re.sub(r"\s+", " ", text.lower().replace("’", "'")).strip()


def _link_words(url: str) -> str:
    """A link's words: its path and name split where a slug splits them ("cardprotector-teal")."""
    return _plain(re.sub(r"[-_/.+%=?&:#]+", " ", url.lower()))


def _clause_before(lowered: str, start: int) -> str:
    """The words of the request's clause before a position."""
    before = lowered[:start]
    ends = list(_CLAUSE_ENDS.finditer(before))
    return before[ends[-1].end():] if ends else before


def _wished_at(rule: Rule, lowered: str, start: int, end: int) -> bool:
    """Whether the rule's words at lowered[start:end] are a wish of the product the request names."""
    before, after = lowered[:start], lowered[end:]
    if rule.not_after and re.search(rf"(?:{rule.not_after})$", before):
        return False
    if rule.not_before and re.match(rule.not_before, after):
        return False
    clause = _clause_before(lowered, start)
    if rule.group != SIZE and not _MADE_OF.search(clause):
        if set(re.findall(r"[a-z]+", clause)) & _OBJECT_WORDS:
            return False  # what the product is for, cleans or goes on ("a cutting board for leather")
    if rule.group in (MATERIAL, FORM, MEANING) and not _MADE_OF.search(clause):
        following = re.match(r"\s*([a-z0-9][a-z0-9'-]*)", after)
        if following is None or following.group(1) in _ENDS_A_NAME:
            return False  # the product's own word ("wine glass", "a glass set"), or nothing after it
        if following.group(1) in _CARE_WORDS:
            return False  # what the product cares for ("leather conditioner", "wool wash")
    return True


def _rule_wish(rule: Rule, product_type: str | None) -> Wish:
    kind = product_type or ""
    shows = rule.shows + "".join(f"|{extra}" for kinds, extra in rule.kind_shows.items() if kind in kinds)
    makers = "|".join(pattern for kinds, pattern in MAKERS.get(rule.name, ()) if not kinds or kind in kinds)
    inherent = bool(kind) and (re.search(rule.said, kind) is not None or re.search(rule.shows, kind) is not None)
    against = rule.against
    if rule.name == "handheld" and kind in HANDHELD_KINDS:
        inherent, against = True, ""  # the kind is held in the hand: nothing says "stick" or "upright" against it
    return Wish(rule.name, rule.group, strict=rule.group in STRICT_GROUPS, inherent=inherent,
                adjective=rule.adjective or rule.name, titled=rule.titled, meaning=rule.meaning, fact=rule.fact,
                shows=shows, against=against, never=rule.never, makers=makers, said=rule.said, kind_words=_kind_words(kind))


def _kind_words(kind: str) -> str:
    """The kind's own nouns as a pattern ("vacuum|cleaner|hoover|vac"), to see whether a note speaks of the kind."""
    words = [w for w in re.findall(r"[a-z]+", kind.lower()) if len(w) >= 3 and w not in ("and", "for", "the")]
    if "vacuum" in words:
        words += ["hoover", "vac"]
    return "|".join(sorted(set(words)))


def _part_wish(what: str, part: str) -> Wish:
    what = what.replace("flip straw", "flip-straw")
    name = f"{what} {part}"
    return Wish(name, PART, strict=False, adjective=name, shows=_PART_SHOWS.get(what, re.escape(what)),
                against=_OTHER_CAPS if what in ("straw", "flip-straw") else _OTHER_LIDS)


@lru_cache(maxsize=256)
def request_wishes(text: str, product_type: str | None) -> tuple[Wish, ...]:
    """The wishes a request names for its product type, in the order it names them (none for a request with no
    product type: a question or a polite no). Kept for the last 256 requests only (module 1, 2 Dec 2026): a request is
    read here by module 1 and again by the answer, and an unbounded cache kept every request the site was ever sent."""
    if not product_type:
        return ()
    from engine.query import correct_typos  # here: engine.query imports this module

    lowered = _plain(correct_typos(text))
    found: list[tuple[int, Wish]] = []
    taken: list[tuple[int, int]] = []
    for m in PART_SAID.finditer(lowered):
        found.append((m.start(), _part_wish(m.group("what"), m.group("part"))))
        taken.append((m.start(), m.end()))
    for rule in RULES:
        if rule.kinds and product_type not in rule.kinds:
            continue
        for m in re.finditer(rf"(?<![a-z0-9'-])(?:{rule.said})(?![a-z0-9'])", lowered):
            if any(s <= m.start() < e for s, e in taken) or not _wished_at(rule, lowered, m.start(), m.end()):
                continue
            found.append((m.start(), _rule_wish(rule, product_type)))
            taken.append((m.start(), m.end()))
            break
    return tuple(wish for _, wish in sorted(found, key=lambda pair: pair[0]))


def wish_spans(lowered: str) -> list[tuple[int, int]]:
    """Where a request (small letters) says a wish of the table, whatever its kind (engine.query leaves these words out
    of a kind it makes: a wish word never becomes a kind)."""
    spans = [(m.start(), m.end()) for m in PART_SAID.finditer(lowered)]
    for rule in RULES:
        spans += [(m.start(), m.end()) for m in re.finditer(rf"(?<![a-z0-9'-])(?:{rule.said})(?![a-z0-9'])", lowered)
                  if _wished_at(rule, lowered, m.start(), m.end())]
    return spans


def wish_names(text: str, product_type: str | None) -> list[str]:
    """The names of the wishes a request names that its kind's own name doesn't say (engine.query.ParsedQuery.wishes)."""
    return [wish.name for wish in request_wishes(text, product_type) if not wish.inherent]


def _found(pattern: str, text: str) -> bool:
    return bool(pattern) and re.search(pattern, text) is not None


def _never(wish: Wish, text: str) -> bool:
    return any(re.search(words, text) and not (excuse and re.search(excuse, text)) for words, excuse in wish.never)


_NEGATED = r"(?:\bnot|\bno|\bnon|\bisn't|\bisnt|\bwithout|\bnever|\brather than|\binstead of)\s+(?:[a-z'-]+\s+){0,2}$"


def _shown_in_note(wish: Wish, note: str) -> bool | None:
    """True when a note says the product has the wish, False when it says it hasn't ("not leather"), else None."""
    said = None
    for m in re.finditer(wish.shows, note):
        if re.search(_NEGATED, note[:m.start()]):
            return False
        said = True
    return said


def _speaks_for_the_kind(wish: Wish, note: str) -> bool:
    """Whether a note that shows a power says it of the product's own kind (P-2): it names no other power ("corded",
    "petrol"), and, if it is a note of more than a name's few words, the power stands within four words before the
    kind's noun ("cordless lawn mower"), not once among other ranges ("Domestic = cordless, uprights, cylinders")."""
    if _MIXED_POWER.search(note):
        return False
    if not wish.kind_words or len(note.split()) <= 8:
        return True
    return re.search(rf"(?:{wish.shows})(?:\W+[a-z0-9+\-]+){{0,4}}?\W+(?:{wish.kind_words})(?:s|es)?\b", note) is not None


def judge(wish: Wish, names: Iterable[str], links: Iterable[str], notes: Iterable[str],
          facts: Collection[str] = ()) -> bool | None:
    """Whether a product has a wish, by what it is: True, False (it is said to be something else), None (unknown).
    `names` are the names it is shown and sold by, `links` the links it shows, `notes` the researched words about it
    (its maker's page's notes, its brand's names), `facts` the researched facts its entry confirms for the request
    ("pfas_free"), which settle a wish naming one first (a fact that clashes left the product out before)."""
    if wish.fact and wish.fact in facts:
        return True
    own = getattr(facts, "power", None)  # a power is judged by the evidence about the product itself (answer._Facts)
    if wish.group == POWER and own is not None:
        names, links, notes = own
    names = [_plain(n) for n in names if n]
    links = [_link_words(link) for link in links if link]
    notes = [_plain(n) for n in notes if n]
    if any(_never(wish, text) for text in names + links + notes):
        return False
    if wish.group == POWER and names and _found(wish.against, names[0]) and not _found(wish.said, names[0]):
        return False  # its own name says it runs the other way ("Corded DeWalt drill"), whatever a link shows (P-9)
    if any(_found(wish.against, text) and not _found(wish.shows, text) for text in links):
        return False  # the link shown is another product ("cardprotector" for a leather wallet)
    if any(_found(wish.shows, text) for text in names + links):
        return True
    if any(_found(wish.against, text) for text in names):
        return False
    if any(_found(wish.makers, text) for text in names):
        return True
    verdicts = [_shown_in_note(wish, note) for note in notes]
    if wish.group == POWER:  # a power said among other ranges, or of another power, confirms nothing (P-2)
        verdicts = [None if v and not _speaks_for_the_kind(wish, note) else v for v, note in zip(verdicts, notes)]
    if False in verdicts:
        return False
    return True if True in verdicts else None


def matches(wishes: Iterable[Wish], names: Iterable[str], links: Iterable[str], notes: Iterable[str],
            facts: Collection[str] = ()) -> bool:
    """Whether a product may be shown for these wishes: none is said otherwise, and every strict one is confirmed."""
    names, links, notes = list(names), list(links), list(notes)
    for wish in wishes:
        verdict = judge(wish, names, links, notes, facts)
        if verdict is False or (verdict is None and wish.strict and not wish.inherent):
            return False
    return True


def thread_about(wishes: Iterable[Wish], title: str) -> bool:
    """Whether a saved thread is about the product as wished, by its title (E5, 1 Dec 2026, for WS-3's finding 23: the
    threads that count for "leather wallet" are the leather-wallet threads, never every wallet's): each wish the kind's
    own name doesn't say is shown in the title, read as a researched note is (judge), so "not leather" or "faux
    leather" counts against it and a title silent on it doesn't count. With no wishes every thread of the kind counts."""
    return all(judge(wish, [], [], [title]) is True for wish in wishes if not wish.inherent)


def line_matches(wishes: Iterable[Wish], line: str) -> bool:
    """Whether a "Look for" line may be shown for these wishes: by its own words, as a product by its name."""
    return matches(wishes, [line], [], [])


# --- What the answer says (wording approved by Noemi, 3a of 2 Dec 2026) ---

WISH_NONE = "None of the {products} we’ve read about so far is confirmed as {wishes}, so none is shown."
# With matching "Also worth a look" items but no pick (E5b, 1 Dec 2026; approved 2 Dec 2026): never "none is confirmed".
WISH_NONE_PICKED = "None of the {wished} we’ve read about so far has enough evidence to be a pick yet."
WISH_ARE = {1: "The pick is {wishes}.", 2: "Both picks are {wishes}.", 3: "All three picks are {wishes}."}
WISH_MEANING_MET = {1: "The pick meets that.", 2: "Both picks meet that.", 3: "All three picks meet that."}
WISH_PART = {1: "It comes with {part}.", 2: "Both come with {part}.", 3: "All three come with {part}."}
WISH_LEFT_OUT = "We left out any whose name or page says they aren’t {wishes}."
WISH_OTHER_PART = "We left out any whose name or page says they come with another kind of {part}."
WISH_SIZE = "Choose {size} when you buy."


def _joined(words: list[str]) -> str:
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]


def said_back(wishes: Iterable[Wish]) -> list[Wish]:
    """The wishes an answer says back: those the kind's own name doesn't say."""
    return [wish for wish in wishes if not wish.inherent]


def wish_note(wishes: Iterable[Wish], products: str, picks: int, confirmed: Mapping[str, int],
              items: int = 0) -> str | None:
    """The one line saying what an answer did with its wishes; None when it has none to say back. `products` is the
    product type's plural, `picks` how many picks are shown, `confirmed` how many of them confirm each wish, `items`
    how many "Also worth a look" items are shown (each matches the wishes, or it wouldn't be)."""
    wishes = said_back(wishes)
    if not wishes:
        return None
    defining = [w for w in wishes if w.strict]
    if picks == 0:
        if not defining:
            return None
        if items:  # "None of the leather wallets we've read about so far has enough evidence to be a pick yet."
            return WISH_NONE_PICKED.format(wished=" ".join([w.adjective for w in defining] + [products]))
        return WISH_NONE.format(products=products, wishes=_joined([w.adjective for w in defining]))
    n = min(picks, 3)
    are = [w.adjective for w in wishes if w.group in (MATERIAL, FORM)
           or (w.group == POWER and confirmed.get(w.name, 0) >= picks)]
    sentences = [WISH_ARE[n].format(wishes=_joined(are))] if are else []
    for wish in wishes:
        if wish.group == MEANING:
            sentences.append(f"{wish.meaning} {WISH_MEANING_MET[n]}")
    unconfirmed = [w.adjective for w in wishes if w.group == POWER and confirmed.get(w.name, 0) < picks]
    if unconfirmed:
        sentences.append(WISH_LEFT_OUT.format(wishes=_joined(unconfirmed)))
    for wish in wishes:
        if wish.group == PART:
            part = wish.name.split()[-1]
            if confirmed.get(wish.name, 0) >= picks:
                sentences.append(WISH_PART[n].format(part=("a " if not part.endswith("s") else "") + wish.name))
            else:
                sentences.append(WISH_OTHER_PART.format(part=part.rstrip("s")))
        elif wish.group == SIZE:
            sentences.append(WISH_SIZE.format(size=wish.name))
    return " ".join(sentences) or None


def wished_name(product_type: str, wishes: Iterable[Wish]) -> str:
    """The product's name with its defining wishes, for the title ("leather wallet", "micellar water")."""
    wishes = [w for w in said_back(wishes) if w.strict]
    for wish in wishes:
        if wish.titled:
            return wish.titled
    return " ".join([w.adjective for w in wishes] + [product_type])
