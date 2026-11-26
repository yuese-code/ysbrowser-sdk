from pathlib import Path
import argparse,html,json,re,shutil,tomllib
from urllib.parse import unquote
from markdown_it import MarkdownIt
from pygments import highlight
from pygments.lexers import get_lexer_by_name,TextLexer
from pygments.formatters import HtmlFormatter

HERE=Path(__file__).resolve().parent
parser=argparse.ArgumentParser(description='Render an offline SDK manual from Markdown.')
parser.add_argument('--root',type=Path,default=HERE.parent/'docs')
ROOT=parser.parse_args().root.resolve()
SDK_VERSION=tomllib.loads((HERE.parent/'pyproject.toml').read_text(encoding='utf-8'))['project']['version']
if not (ROOT/'README.md').is_file():raise SystemExit('Manual README.md not found: '+str(ROOT))
ASSETS=ROOT/'assets';ASSETS.mkdir(exist_ok=True)
for f in ('theme.css','app.js'):shutil.copy2(HERE/f,ASSETS/f)
PAGES={str(p.relative_to(ROOT)).replace('\\','/'):p.read_text(encoding='utf-8') for p in ROOT.rglob('*.md')}
TITLES={k:v.splitlines()[0].lstrip('# ') for k,v in PAGES.items()}
GUIDES=[('README.md','开始使用'),('installation.md','安装与快速开始'),('browser-context.md','浏览器与 Context'),('fingerprint.md','指纹与 GPU'),('context-options.md','Context 选项'),('proxy.md','代理与出口检查'),('adblock.md','广告过滤'),('storage.md','配置与登录状态'),('mouse.md','鼠标操作总览'),('drag-element.md','drag_element 详解'),('result-structures.md','返回结构速查'),('page-locator.md','页面与定位器'),('diagnostics-errors.md','诊断与异常'),('troubleshooting.md','常见问题'),('examples/README.md','可运行示例')]
renderer=MarkdownIt('commonmark',{'html':False}).enable('table')
def slug(text):return re.sub(r'-+','-',re.sub(r'[^\w\u4e00-\u9fff-]+','-',text.lower()).replace('_','-')).strip('-')
def heading(tokens,index,options,env):
    token=tokens[index];title=tokens[index+1].content;base=slug(title)
    count=env['ids'].get(base,0);env['ids'][base]=count+1;ident=base+('-'+str(count+1) if count else '')
    token.attrSet('id',ident)
    env['headings'].append((int(token.tag[1:]),title,ident))
    return renderer.renderer.renderToken(tokens,index,options,env)
def link(tokens,index,options,env):
    token=tokens[index];href=token.attrGet('href') or ''
    if not re.match(r'^[a-z]+:',href):
        href=href.replace('.md','.html')
        if '#' in href:
            path,fragment=href.split('#',1)
            href=path+'#'+slug(unquote(fragment))
        token.attrSet('href',href)
    return renderer.renderer.renderToken(tokens,index,options,env)
def fence(tokens,index,options,env):
    token=tokens[index];parts=token.info.strip().split();language=parts[0] if parts else 'text';signature='signature' in parts
    # Signatures from the native reference are not runnable function declarations.
    if token.content.lstrip().startswith(('def ','async def ')) and not re.search(r'\n\s+\S',token.content):signature=True
    try:lexer=get_lexer_by_name({'powershell':'powershell','py':'python','javascript':'javascript','js':'javascript'}.get(language,language))
    except Exception:lexer=TextLexer()
    rendered=highlight(token.content,lexer,HtmlFormatter(nowrap=True))
    label={'python':'Python','powershell':'PowerShell','json':'JSON','text':'文本','bash':'Shell'}.get(language,language)
    if signature:label+=' · API 签名'
    elif language=='python' and re.search(r'\bawait\b',token.content):label+=' · 异步'
    return '<div class="code-block'+(' signature' if signature else '')+'"><div class="code-toolbar"><span>'+html.escape(label)+'</span><button class="copy-code" type="button" aria-label="复制代码">复制代码</button></div><pre class="highlight"><code>'+rendered+'</code></pre></div>\n'
renderer.renderer.rules['heading_open']=heading;renderer.renderer.rules['link_open']=link;renderer.renderer.rules['fence']=fence
renderer.renderer.rules['table_open']=lambda *args:'<div class="table-wrap"><table>\n'
renderer.renderer.rules['table_close']=lambda *args:'</table></div>\n'

def nav(current,prefix):
    def item(key,title):
        return '<a href="'+prefix+key.replace('.md','.html')+'"'+(' aria-current="page"' if current==key else '')+'>'+html.escape(title)+'</a>'
    result='<div class="nav-label">使用指南</div>'+''.join(item(k,v) for k,v in GUIDES)
    for folder,title in [('reference/','SDK 类型参考'),('native-reference/','Patchright 原生参考')]:
        result+='<details'+(' open' if current.startswith(folder) else '')+'><summary>'+title+'</summary><div class="nested">'
        result+=item('api-reference.md','全部 SDK 类型') if folder=='reference/' else item(folder+'README.md','原生对象目录')
        result+=''.join(item(k,TITLES[k].removeprefix('原生 ')) for k in sorted(PAGES) if k.startswith(folder) and not k.endswith('/README.md'))
        result+='</div></details>'
    return result+'<div class="footnote">SDK 0.11.0 · Windows<br>离线可读 · Ctrl K 搜索</div>'

SEARCH=[]
for filename,content in PAGES.items():
    prefix='../'*(len(Path(filename).parts)-1)
    env={'ids':{},'headings':[]};body=renderer.render(content,env)
    toc_levels=(2,) if filename.startswith(('reference/','native-reference/')) else (2,3)
    toc=''.join('<a class="level'+str(level)+'" href="#'+html.escape(ident)+'">'+html.escape(title)+'</a>' for level,title,ident in env['headings'] if level in toc_levels)
    title=TITLES[filename]
    category='SDK 类型参考' if filename.startswith('reference/') else 'Patchright 原生参考' if filename.startswith('native-reference/') else '使用指南'
    page='''<!doctype html><html lang="zh-CN" data-doc-root="'''+prefix+'''"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>'''+html.escape(title)+''' · YSbrowser 文档</title><link rel="stylesheet" href="'''+prefix+'''assets/theme.css"></head><body>
<a class="skip" href="#doc-main">跳到正文</a><header class="topbar"><button class="icon-button menu-button" id="menu-toggle" aria-label="打开目录">目录</button><a class="brand" href="'''+prefix+'''README.html"><span class="brand-icon">YS</span><span class="brand-label">YSbrowser</span><span class="version">0.11.0</span></a><button class="search-open" id="search-open"><span>搜索文档与 API</span><kbd>Ctrl K</kbd></button><button class="icon-button font-button" id="font-toggle" aria-label="切换大字号">字号 A+</button><button class="icon-button" id="theme-toggle" aria-label="切换明暗主题">明 / 暗</button></header>
<nav class="sidebar" aria-label="手册目录">'''+nav(filename,prefix)+'''</nav><main id="doc-main"><div class="eyebrow"><span></span>'''+category+''' / YSBROWSER SDK</div>'''+body+'''<footer class="page-footer"><span>适用 SDK 0.11.0 · Patchright 1.64.2</span><a href="#doc-main">返回顶部 ↑</a></footer></main><aside class="toc"><div class="toc-title">本页目录</div>'''+toc+'''</aside>
<dialog id="search-dialog" aria-label="搜索文档"><div class="search-head"><input id="search-input" type="search" placeholder="搜索 API、参数或常见问题" autocomplete="off" aria-label="搜索关键词"><button class="icon-button" id="search-close">关闭</button></div><div class="search-body" id="search-results"></div><div class="search-bottom">本地全文索引，无需联网 · Esc 关闭</div></dialog><script src="'''+prefix+'''assets/search-index.js"></script><script src="'''+prefix+'''assets/app.js"></script></body></html>'''
    page=page.replace('<span class="version">0.11.0</span>', '<span class="version">'+SDK_VERSION+'</span>').replace('SDK 0.11.0 · Windows','SDK '+SDK_VERSION+' · Windows / Linux').replace('适用 SDK 0.11.0 · Patchright','适用 SDK '+SDK_VERSION+' · Patchright')
    (ROOT/Path(filename).with_suffix('.html')).write_text(page,encoding='utf-8')
    # Index rendered sections, retaining full parameter text for local search.
    sections=re.split(r'(<h[1-3] id="[^"]+">.*?</h[1-3]>)',body,flags=re.S)
    for i in range(1,len(sections),2):
        match=re.match(r'<h[1-3] id="([^"]+)">(.*?)</h[1-3]>',sections[i],re.S)
        if not match:continue
        section_title=html.unescape(re.sub('<[^>]+>','',match.group(2)))
        text=html.unescape(re.sub('<[^>]+>',' ',sections[i+1] if i+1<len(sections) else ''))
        text=re.sub(r'\s+',' ',text).strip()
        SEARCH.append({'page':title,'title':section_title,'url':str(Path(filename).with_suffix('.html')).replace('\\','/')+'#'+match.group(1),'text':text[:10000]})
(ASSETS/'search-index.js').write_text('window.DOC_SEARCH = '+json.dumps(SEARCH,ensure_ascii=False,separators=(',',':'))+';',encoding='utf-8')
(HERE/'render-manifest.json').write_text(json.dumps({'html_pages':len(PAGES),'search_sections':len(SEARCH)},indent=2))
print('Rendered',len(PAGES),'pages;',len(SEARCH),'search sections')
