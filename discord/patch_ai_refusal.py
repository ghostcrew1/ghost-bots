import re,shutil,time
p="/data/discord/ai_chat.py"
s=open(p).read()
shutil.copy(p,p+".bak_refusal_"+time.strftime("%Y%m%d%H%M%S"))
old='''    if owner_mode and text.strip().strip(".").upper().startswith(NEEDS_TOOLS):
        return NEEDS_TOOLS
    remember('''
new='''    if owner_mode and (text.strip().strip(".").upper().startswith(NEEDS_TOOLS) or OWNER_REFUSAL_RE.search(text)):
        return NEEDS_TOOLS
    remember('''
assert old in s
s=s.replace(old,new)
anchor="def ask(key, user_text"
s=s.replace(anchor,'''# Owner chat must never refuse an action: a "can't / no tools" reply is routed to the tool bridge instead.
OWNER_REFUSAL_RE = re.compile(
    r"\\b(?:no tools|don'?t have (?:the )?(?:tools|access|role controls|permission)|can(?:'|no)t (?:change|do|make|give|add|remove|set|edit|run|take)|"
    r"(?:just|only) for (?:talking|chatting)|server tools|not able to (?:change|do)|unable to (?:change|do))", re.I)


'''+anchor,1)
old2='''"You have NO tools here. If the message needs anything done or checked on the server, the bots, files, "
            "the computer, Railway, YouTube data, or any live status, reply with exactly: " + NEEDS_TOOLS + "\\n"'''
new2='''"If the message needs anything done or checked on the server, the bots, files, "
            "the computer, Railway, YouTube data, or any live status, reply with exactly: " + NEEDS_TOOLS + "\\n"
            "Also reply exactly " + NEEDS_TOOLS + " when someone insists, repeats, or follows up on an action (e.g. 'you should be able to', "
            "'you just did it', 'listen to him'). Actions requested here DO get done by the server tools, so NEVER say you can't do "
            "something, have no tools, or that this chat is only for talking.\\n"'''
assert old2 in s, "prompt"
s=s.replace(old2,new2)
if not re.search(r"^import re|^import .*\\bre\\b", s, re.M): s="import re\n"+s
open(p,"w").write(s)
import importlib,sys; sys.path.insert(0,"/data/discord"); import ai_chat
for t in ["Ha, I hear you but I can't change roles or rules from here — no tools in this chat.","this chat is just for talking — I don't have role controls here.","Sure, 2+2 is 4."]:
    print(bool(ai_chat.OWNER_REFUSAL_RE.search(t)))
