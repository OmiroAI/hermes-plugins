"""Human references are labels, never authorization or filesystem identifiers."""
import re

# Version-one ordering is frozen: existing jobs without a stored name use this mapping.
FIRST = ('Amber Aspen Birch Cedar Cherry Clover Coral Dawn Dune Elm Ember Fern Hazel Indigo Ivy Jade Lake Linden Maple Meadow Mint Moss Olive Pearl Pine Reed River Rowan Sage Silver Sunny Willow').split()
SECOND = ('Badger Bear Bee Bison Crane Deer Dolphin Dove Eagle Elk Falcon Finch Heron Koala Lark Lemur Lion Lynx Otter Owl Panda Puffin Rabbit Raven Robin Seal Sparrow Swan Tiger Wren Fox Wolf').split()


def generated_name(key):
    if not isinstance(key,str) or not re.fullmatch(r'[a-f0-9]{32}',key):
        raise ValueError('Invalid internal job reference')
    return FIRST[int(key[:2],16)%len(FIRST)]+' '+SECOND[int(key[2:4],16)%len(SECOND)]


def display_name(job):
    name=job.get('name')
    if isinstance(name,str) and re.fullmatch(r'[A-Za-z]+ [A-Za-z]+(?: [2-9][0-9]*| 1[0-9]+)?',name) and len(name)<=64:
        return name
    return generated_name(job['id'])


def allocate_name(key,jobs):
    base=generated_name(key);used={display_name(j).casefold() for j in jobs}
    name=base;number=1
    while name.casefold() in used:
        number+=1;name=base+' '+str(number)
    return name


def normalized(reference):
    return ' '.join(reference.replace('-',' ').split()).casefold()


def matches(job,reference):
    return reference.strip().casefold()==job['id'] or normalized(reference)==normalized(display_name(job))


def mentioned(job,text):
    name=re.escape(display_name(job)).replace(r'\ ',r'[\s-]+')
    return bool(re.search(r'(?<!\w)(?:'+re.escape(job['id'])+'|'+name+r')(?!\w|[\s-]+[0-9])',text,re.I))
