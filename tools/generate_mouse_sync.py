import ast,copy,shutil
from pathlib import Path
ROOT=Path(__file__).resolve().parent
DST=ROOT.parent

class Sync(ast.NodeTransformer):
    def visit_AsyncFunctionDef(self,node):
        node=self.generic_visit(node)
        return ast.copy_location(ast.FunctionDef(name=node.name,args=node.args,body=node.body,decorator_list=node.decorator_list,returns=node.returns,type_comment=node.type_comment),node)
    def visit_Await(self,node):return self.visit(node.value)
    def visit_AsyncWith(self,node):
        node=self.generic_visit(node)
        return ast.copy_location(ast.With(items=node.items,body=node.body,type_comment=node.type_comment),node)
    def visit_Call(self,node):
        node=self.generic_visit(node)
        if isinstance(node.func,ast.Attribute) and isinstance(node.func.value,ast.Name) and node.func.value.id=='asyncio':
            if node.func.attr=='sleep':node.func.value.id='time'
            elif node.func.attr=='to_thread':return ast.Call(func=node.args[0],args=node.args[1:],keywords=node.keywords)
            else:raise ValueError('Unexpected async call: '+node.func.attr)
        for kw in node.keywords:
            if kw.arg=='async_mode':kw.value=ast.Constant(value=False)
        return node

source=(ROOT/'mouse_async_template.py').read_text(encoding='utf-8')
tree=ast.parse(source)
sync=copy.deepcopy(next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=='AsyncTrajectoryMouse'))
sync.name='SyncTrajectoryMouse'
release=ast.parse('''def _release_button(self, button, click_count=1):
    if not self.page.is_closed():
        if click_count == 1:
            self.page.mouse.up(button=button)
        else:
            self.page.mouse.up(button=button, click_count=click_count)
    self._state.buttons.discard(button)
''').body[0]
sync.body=[release if n.name=='_release_button' else Sync().visit(n) for n in sync.body]
sync=ast.fix_missing_locations(sync)
(DST/'src/ysbrowser_sdk/mouse.py').write_text(source+'\n\n# Synchronous counterpart generated from the same operation definitions.\n'+ast.unparse(sync)+'\n',encoding='utf-8')
