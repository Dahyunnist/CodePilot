"""Public synthetic repair fixtures. Only the description and faulty expression go to the model."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Case:
    name: str
    issue: str
    broken: str
    reference: str
    examples: tuple


# Each example is (input, expected output). Input is named x.
CASES = [
    Case("even","True for even integers","x%2==1","x%2==0",((0,True),(-3,False))),
    Case("nonnegative","Accept zero and positive values","x>0","x>=0",((0,True),(-1,False))),
    Case("absolute","Absolute distance to zero","-x","abs(x)",((2,2),(-3,3))),
    Case("cap","Cap at 100 without changing smaller numbers","max(100,x)","min(100,x)",((110,100),(8,8))),
    Case("floor","Floor division by ten including negatives","int(x/10)","x//10",((-1,-1),(20,2))),
    Case("ceil","Number of boxes of 6 for nonnegative units","x//6","(x+5)//6",((7,2),(0,0))),
    Case("square","Return square","x^2","x**2",((3,9),(-4,16))),
    Case("discount","Return price after 20 percent discount","x*0.2","x*0.8",((100,80),(50,40))),
    Case("minutes","Convert seconds to tuple of minutes and leftover seconds","divmod(x,100)","divmod(x,60)",((125,(2,5)),(60,(1,0)))),
    Case("range","Integer membership 1 through 10 inclusive","1<x<10","1<=x<=10",((1,True),(10,True),(11,False))),
    Case("trim","Strip surrounding whitespace only","x.rstrip()","x.strip()",((" a b ","a b"),("\t",""))),
    Case("reverse","Reverse all characters","x[1:]","x[::-1]",(("abc","cba"),("",""))),
    Case("initial","First character or empty string","x[0]","x[:1]",(("",""),("ab","a"))),
    Case("suffix","Last two characters","x[:2]","x[-2:]",(("abcd","cd"),("a","a"))),
    Case("words","Split on any whitespace, dropping empty parts","x.split(' ')","x.split()",((" a  b",["a","b"]),("",[]))),
    Case("casefold","Caseless Unicode normalization using casefold","x.lower()","x.casefold()",(("Straße","strasse"),("A","a"))),
    Case("remove-prefix","Remove one literal pre: prefix","x.lstrip('pre:')","x.removeprefix('pre:')",(("pre:pep","pep"),("pep","pep"))),
    Case("extension","Text after final dot, or whole string when no dot","x.split('.')[1]","x.rsplit('.',1)[-1]",(("a.b.c","c"),("file","file"))),
    Case("join","Join strings with a comma without trailing delimiter","''.join(x)","','.join(x)",((["a","b"],"a,b"),([],""))),
    Case("count","Count lowercase a occurrences","x.find('a')","x.count('a')",(("aba",2),("",0))),
    Case("total","Sum list including empty","sum(x,1)","sum(x)",(([],0),([3,2],5))),
    Case("minimum","Smallest number or None","max(x,default=None)","min(x,default=None)",(([3,1],1),([],None))),
    Case("last","Last item or None","x[0] if x else None","x[-1] if x else None",(([1,2],2),([],None))),
    Case("sorted","Ascending list retaining duplicates","sorted(set(x))","sorted(x)",(([2,1,1],[1,1,2]),([],[]))),
    Case("positive","Only strictly positive numbers","[v for v in x if v>=0]","[v for v in x if v>0]",(([0,1,-2],[1]),([],[]))),
    Case("all","True if every element truthy including vacuous truth","any(x)","all(x)",(([],True),([1,0],False))),
    Case("any","True if at least one value is negative","all(v<0 for v in x)","any(v<0 for v in x)",(([2,-1],True),([],False))),
    Case("none","Remove only None values","list(filter(bool,x))","[v for v in x if v is not None]",(([0,None,False],[0,False]),([],[]))),
    Case("lookup","Lookup key count defaulting to 0","x['count']","x.get('count',0)",(({},0),({"count":3},3))),
    Case("keys","Sorted dictionary keys as list","sorted(x.values())","sorted(x)",(({"b":1,"a":0},["a","b"]),({},[]))),
    Case("dedupe","Deduplicate preserving first appearance","sorted(set(x))","list(dict.fromkeys(x))",(([2,1,2],[2,1]),([],[]))),
    Case("rotate","Rotate left once, including empty lists","x[1:]+x[-1:]","x[1:]+x[:1]",(([1,2,3],[2,3,1]),([],[]))),
    Case("flatten","Flatten exactly one level","list(x)","[v for row in x for v in row]",(([[1],[],[2]],[1,2]),([],[]))),
    Case("chunks","Chunk into lists of 3 retaining tail","[x[i:i+3] for i in range(0,len(x)-2,3)]","[x[i:i+3] for i in range(0,len(x),3)]",(([1,2,3,4],[[1,2,3],[4]]),([],[]))),
    Case("pairs","Adjacent overlapping pairs as tuples","list(zip(x,x))","list(zip(x,x[1:]))",(([1,2,3],[(1,2),(2,3)]),([1],[]))),
    Case("transpose","Transpose rectangular rows to lists","list(zip(*x))","[list(row) for row in zip(*x)]",(([[1,2],[3,4]],[[1,3],[2,4]]),([],[]))),
    Case("mean","Arithmetic mean, zero for empty","sum(x)//len(x)","sum(x)/len(x) if x else 0",(([1,2],1.5),([],0))),
    Case("prefix-sum","Inclusive running sums as list","[sum(x[:i]) for i in range(len(x))]","[sum(x[:i+1]) for i in range(len(x))]",(([2,-1,3],[2,1,4]),([],[]))),
    Case("deltas","Successive differences next minus previous","[a-b for a,b in zip(x,x[1:])]","[b-a for a,b in zip(x,x[1:])]",(([1,4,3],[3,-1]),([],[]))),
    Case("positions","Zero-based indices for truthy items","[i for i,v in enumerate(x,1) if v]","[i for i,v in enumerate(x) if v]",(([True,0,2],[0,2]),([],[]))),
    Case("inventory","Sum price times quantity for list of pairs","sum(p for p,q in x)","sum(p*q for p,q in x)",(([(5,2),(1,3)],13),([],0))),
    Case("shipping","Free shipping at 100 or more, else 5","0 if x>100 else 5","0 if x>=100 else 5",((100,0),(99,5))),
    Case("balance","Apply signed transactions but never return negative final balance","sum(x)","max(0,sum(x))",(([-3,1],0),([-5,8],3))),
    Case("tax","Whole tax cents at 5 percent rounded half up on nonnegative cents","round(x/20)","(x+10)//20",((10,1),(29,1),(30,2))),
    Case("page","First page of up to 3 records","x[:2]","x[:3]",(([1,2,3,4],[1,2,3]),([],[]))),
    Case("cursor","Next cursor for (offset,size,total) or None at end","x[0]+x[1] if x[0]+x[1]<=x[2] else None","x[0]+x[1] if x[0]+x[1]<x[2] else None",(((5,5,10),None),((0,5,8),5))),
    Case("ttl","Expired at or after expiry for (now,expiry)","x[0]>x[1]","x[0]>=x[1]",(((1,1),True),((1,2),False))),
    Case("retry","Exponential delay for attempt starting at zero, capped at 60","2**x","min(60,2**x)",((6,60),(0,1))),
    Case("http","Success for HTTP 2xx only","200<=x<=300","200<=x<300",((300,False),(299,True),(199,False))),
    Case("missing","Default to 9 only for missing key value, preserve falsy values","x.get('value') or 9","x.get('value',9)",(({"value":0},0),({},9),({"value":None},None))),
    Case("normalize","Collapse whitespace to single spaces and strip","x.strip()","' '.join(x.split())",((" a  b ","a b"),("\t",""))),
    Case("header","Lowercase and trim dictionary keys","{k.lower():v for k,v in x.items()}","{k.strip().lower():v for k,v in x.items()}",(({" A ":1},{"a":1}),({},{}))),
    Case("query","Text before first question mark","x.split('?')[-1]","x.partition('?')[0]",(("/api?a=b","/api"),("/","/"))),
    Case("domain","Lowercase email domain after final at sign","x.split('@')[0]","x.rsplit('@',1)[1].lower()",(("a@B.COM","b.com"),("a@b@C","c"))),
    Case("escape","HTML escape only ampersands and angle brackets","x.replace('<','&lt;')","x.replace('&','&amp;').replace('<','&lt;').replace('>','&gt;')",(("<&>","&lt;&amp;&gt;"),('"','"'))),
    Case("slug","Hyphenate words and lowercase, discard extra spaces","x.lower().replace(' ','-')","'-'.join(x.lower().split())",((" A  B ","a-b"),("",""))),
    Case("mask","Mask every character except last four using stars","x[-4:]","'*'*(len(x)-4)+x[-4:]",(("123456","**3456"),("abc","abc"))),
    Case("palindrome","Ignore nonalphanumeric characters and case for ASCII palindrome","x==x[::-1]","''.join(c.lower() for c in x if c.isalnum())==''.join(c.lower() for c in x[::-1] if c.isalnum())",(("A,ba!",True),("abc",False))),
    Case("lines","Count logical lines without extra trailing blank line","len(x.split('\\n'))","len(x.splitlines())",(("a\nb\n",2),("",0))),
    Case("partition","Split key=value once as two element list","x.split('=')","x.split('=',1)",(("a=b=c",["a","b=c"]),("k=",["k",""]))),
    Case("bool","Parse truthy strings yes, true, 1 ignoring case and whitespace","bool(x)","x.strip().lower() in ('yes','true','1')",(("false",False),(" YES ",True),("0",False))),
    Case("hex","Parse hexadecimal text","int(x)","int(x,16)",(("ff",255),("10",16))),
    Case("binary","Binary string without prefix padded to at least 8 digits","bin(x)","format(x,'08b')",((5,"00000101"),(256,"100000000"))),
    Case("version","Numeric tuple of dotted version parts","tuple(x.split('.'))","tuple(map(int,x.split('.')))",(("1.10",(1,10)),("0",(0,)))),
    Case("utf8","Count UTF8 bytes","len(x)","len(x.encode('utf8'))",(("中",3),("🙂",4),("",0))),
    Case("leap","Gregorian leap year","x%4==0","x%4==0 and (x%100!=0 or x%400==0)",((1900,False),(2000,True),(2024,True))),
    Case("clock","Minutes since midnight for HH:MM","int(x.replace(':',''))","int(x[:2])*60+int(x[3:])",(("12:30",750),("00:05",5))),
    Case("overnight","Elapsed minutes for start,end minute pair modulo one day","x[1]-x[0]","(x[1]-x[0])%1440",(((1430,5),15),((10,10),0))),
    Case("interval","Length of intersection of two half-open intervals (a,b,c,d)","min(x[1],x[3])-max(x[0],x[2])","max(0,min(x[1],x[3])-max(x[0],x[2]))",(((1,2,4,8),0),((0,5,2,7),3))),
    Case("weekday","Shift weekday index 0..6 by signed days in pair","sum(x)%5","sum(x)%7",(((0,-1),6),((6,2),1))),
    Case("dictmerge","Merge two dicts with second winning","{**x[1],**x[0]}","{**x[0],**x[1]}",((({"a":1},{"a":2}),{"a":2}),(({},{"b":3}),{"b":3}))),
    Case("invert","Invert unique dictionary mapping","dict(x)","{v:k for k,v in x.items()}",(({"a":1},{1:"a"}),({},{}))),
    Case("nested","Get profile name or None even for null profile","x['profile']['name']","(x.get('profile') or {}).get('name')",(({"profile":None},None),({},None),({"profile":{"name":"A"}},"A"))),
    Case("frequency","Count hashable elements into dict","{v:1 for v in x}","{v:x.count(v) for v in x}",((["a","b","a"],{"a":2,"b":1}),([],{}))),
    Case("group","Group key-value pairs into lists in encounter order","dict(x)","{k:[v for a,v in x if a==k] for k,_ in x}",(([("a",2),("a",1)],{"a":[2,1]}),([],{}))),
    Case("union","Sorted distinct union of two integer lists","sorted(x[0]+x[1])","sorted(set(x[0])|set(x[1]))",((([2,2],[2,1]),[1,2]),(([],[]),[]))),
    Case("difference","Remove items in second list retaining first list order and multiplicity","sorted(set(x[0])-set(x[1]))","[v for v in x[0] if v not in x[1]]",((([3,3,2,1],[2]),[3,3,1]),(([],[1]),[]))),
    Case("mapping","Zip keys and values skipping unmatched tails as dict","dict(zip(*x,strict=True))","dict(zip(*x))",(((['a','b'],[1]),{'a':1}),(([],[]),{}))),
    Case("stable","Stable descending sort of (name,score) by score only","sorted(x,reverse=True)","sorted(x,key=lambda v:v[1],reverse=True)",(([('a',1),('b',1),('c',2)],[('c',2),('a',1),('b',1)]),([],[]))),
    Case("rank","Dense ascending ranks from 1 in original order","[sorted(x).index(v)+1 for v in x]","[sorted(set(x)).index(v)+1 for v in x]",(([3,1,1,2],[3,1,1,2]),([],[]))),
    Case("median","Median of nonempty numeric list including even lengths","sorted(x)[len(x)//2]","(sorted(x)[len(x)//2]+sorted(x)[(len(x)-1)//2])/2",(([3,1],2),([4,1,2],2))),
    Case("second","Second largest distinct number or None","sorted(x)[-2]","sorted(set(x))[-2] if len(set(x))>1 else None",(([3,3,1],1),([2],None))),
    Case("mode","Most frequent element breaking ties by first occurrence for nonempty input","max(x)","max(x,key=x.count)",(([1,2,1],1),([2,3],2))),
    Case("dot","Dot product for pair of equal length vectors","sum(x[0])+sum(x[1])","sum(a*b for a,b in zip(*x))",((([1,2],[3,4]),11),(([],[]),0))),
    Case("norm","Euclidean length","sum(abs(v) for v in x)","sum(v*v for v in x)**0.5",(([3,-4],5),([],0))),
    Case("weighted","Weighted mean of value,weight pairs or None for zero total weight","sum(v*w for v,w in x)/len(x)","sum(v*w for v,w in x)/sum(w for v,w in x) if sum(w for v,w in x) else None",(([(3,2),(6,1)],4),([(4,0)],None))),
    Case("windows","All sums of exactly three consecutive entries","[sum(x[i:i+3]) for i in range(len(x))]","[sum(x[i:i+3]) for i in range(len(x)-2)]",(([1,2,3,4],[6,9]),([1],[]))),
    Case("matrix","Clockwise rotate square nested list by 90 degrees","x[::-1]","[list(r) for r in zip(*x[::-1])]",(([[1,2],[3,4]],[[3,1],[4,2]]),([],[]))),
    Case("diagonal","Sum main diagonal of square matrix","sum(map(sum,x))","sum(r[i] for i,r in enumerate(x))",(([[1,2],[3,4]],5),([],0))),
    Case("grid","Return independent rows in x by x zero matrix","[[0]*x]*x","[[0]*x for _ in range(x)]",((2,[[0,0],[0,0]]),(0,[]))),
    Case("prime","Integer primality including numbers below 2","all(x%i for i in range(2,x))","x>=2 and all(x%i for i in range(2,int(x**0.5)+1))",((1,False),(-2,False),(2,True),(49,False))),
    Case("bits","Number of one bits in absolute integer","x.bit_length()","x.bit_count()",((8,1),(-7,3),(0,0))),
    Case("power","True only for positive powers of two","(x&(x-1))==0","x>0 and (x&(x-1))==0",((0,False),(1,True),(6,False))),
    Case("gcd","Greatest common divisor of pair of positive integers without imports","min(x)","max(i for i in range(1,min(x)+1) if x[0]%i==x[1]%i==0)",(((12,18),6),((3,7),1))),
    Case("polynomial","Evaluate descending coefficients at argument: x=(coefficients,argument)","sum(c*x[1]**i for i,c in enumerate(x[0]))","sum(c*x[1]**i for i,c in enumerate(reversed(x[0])))",((([2,3,4],2),18),(([],5),0))),
    Case("brackets","Balanced parentheses string: no negative prefix and final balance zero","x.count('(')==x.count(')')","x.count('(')==x.count(')') and all(x[:i].count('(')>=x[:i].count(')') for i in range(len(x)))",((")(",False),("(())",True),("(",False))),
    Case("anagram","Case-insensitive anagrams ignoring all whitespace, respect duplicates","set(x[0])==set(x[1])","sorted(''.join(x[0].split()).casefold())==sorted(''.join(x[1].split()).casefold())",((("aab","ab"),False),(("A b","Ba"),True))),
    Case("profit","Maximum single buy then later sell profit or zero","max(x)-min(x)","max([0]+[p-min(x[:i]) for i,p in enumerate(x) if i])",(([9,2,5,1],3),([3,2],0),([],0))),
    Case("prefix","Longest common string prefix of nonempty list","min(x)","max((x[0][:i] for i in range(len(x[0])+1) if all(s.startswith(x[0][:i]) for s in x)),key=len)",((["flower","flow","flight"],"fl"),(["a","b"],""))),
    Case("runlength","Compress consecutive identical characters into (character,count) tuples","[(v,x.count(v)) for v in dict.fromkeys(x)]","[(x[i],next((j for j in range(i+1,len(x)) if x[j]!=x[i]),len(x))-i) for i in range(len(x)) if not i or x[i]!=x[i-1]]",(("aabaa",[("a",2),("b",1),("a",2)]),("",[]))),
]

def passes(case, expression):
    """Execute only trusted fixture expressions locally. Model evaluation uses isolated Docker."""
    try:
        fn = eval("lambda x: (" + expression + ")")
        for value, expected in case.examples:
            actual = fn(value)
            if actual != expected or (isinstance(expected, bool) and actual is not expected):
                return False
            if case.name == "grid" and len({id(row) for row in actual}) != len(actual):
                return False
        return True
    except Exception:
        return False
