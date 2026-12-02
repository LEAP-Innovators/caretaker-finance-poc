"""One stable key per shop, so bills and card lines that name the same shop many ways can be compared.

Bills and card lines name the same shop many ways ("SQ *ACE HDWE #1234 03/11", "ACE HDWE 5678", "Wal-Mart", "WALMART
#5521"). The key keeps the words that name the shop and drops what changes from one payment to the next: processor
prefixes, store numbers, dates and punctuation.
"""
import re
import unicodedata

VERSION = 1
# Card-processor and bank wording in front of the shop's name. Reviewed list; changing it is a new VERSION.
PREFIXES = ('debit card purchase', 'checkcard', 'purchase authorized on', 'pos purchase', 'pos', 'ach debit', 'ach',
            'paypal *', 'pp*', 'sq *', 'sq*', 'tst*', 'tst *', 'sp *', 'sp*')
WORDS = 4
# A prefix that ends in a letter must end a word ("pos" never takes the start of "post office").
_PREFIX = re.compile(r'^(?:' + '|'.join(re.escape(p) + (r'\b' if p[-1].isalnum() else '')
                                         for p in sorted(PREFIXES, key=len, reverse=True)) + r')\s*')
# A word with three or more digits in a row is a store, terminal or card number ("#1234", "S123456"): dropped whole.
_LONG_NUMBER = re.compile(r'\w*\d{3,}\w*')
# Joined words stay one word: "7-Eleven" keeps its 7, "Wal-Mart" meets "Walmart", "Lowe's" meets "Lowes".
_JOINER = re.compile(r"(?<=\w)[-'’](?=\w)")
_NOT_A_WORD = re.compile(r'[\W_]+')


def shop_key(text):
    """The shop key for a name, or None when nothing names a shop."""
    value = unicodedata.normalize('NFKC', text or '').casefold().strip()
    while True:
        shorter = _PREFIX.sub('', value, count=1).strip()
        if shorter == value:
            break
        value = shorter
    words = [word for word in _NOT_A_WORD.sub(' ', _LONG_NUMBER.sub(' ', _JOINER.sub('', value))).split() if not word.isdigit()]
    return ' '.join(words[:WORDS]) if words else None
