// Diagnostic-only pinned DOCX guest, no vendor JS or WASI imports.
'use strict';

function readWordBody(bytes, input) {
  let vm;
  const imports=Object.assign(Object.create(null),{
    __wbg_new_227d7c05414eb861:()=>null,
    __wbg_stack_3b0d974bbf31e44f:()=>{throw Error('guest stack disabled');},
    __wbg_error_a6fa202b58aa1cd3:()=>{throw Error('guest log disabled');},
    __wbg___wbindgen_throw_344f42d3211c4765:()=>{throw Error('guest error');},
    __wbindgen_cast_0000000000000001:()=>null,
    __wbindgen_init_externref_table:()=>{const table=vm.__wbindgen_externrefs;const start=table.grow(4);[undefined,null,true,false].forEach((v,i)=>table.set(start+i,v));}
  });
  const module_=new WebAssembly.Module(bytes), host='./docx_wasm_bg.js';
  const names=WebAssembly.Module.imports(module_);
  if(names.length!==6 || names.some(x=>x.kind!=='function'||x.module!==host||!Object.hasOwn(imports,x.name)))throw Error('unknown guest import');
  vm=new WebAssembly.Instance(module_,{[host]:imports}).exports;
  if(typeof vm.__wbindgen_start==='function')vm.__wbindgen_start();
  const ptr=vm.__wbindgen_malloc(input.length,1)>>>0;
  new Uint8Array(vm.memory.buffer,ptr,input.length).set(input);
  const [p,l,,err]=vm.readDocx(ptr,input.length);
  if (err) throw Error('invalid_word_package');
  {
    if(l<1||l>1024*1024)throw Error('oversize result');
    const json=JSON.parse(new TextDecoder('utf-8',{fatal:true}).decode(new Uint8Array(vm.memory.buffer,p>>>0,l)));
    if(!Array.isArray(json.document?.children))throw Error('missing source blocks');
    const data=(item,type)=>item?.type===type ? item.data : undefined;
    const text=(p)=> (data(p,'paragraph')?.children??[]).flatMap(r=>(data(r,'run')?.children??[])
        .map(t=>data(t,'text')?.text??'')).join('');
    const rows=[]; let chars=0;
    function push(location,value){
       if(!value)return;
       chars+=value.length;
       if(rows.length>=32||chars>8192)throw Error('preview bound');
       rows.push({location,text:value,kind:'text'});
    }
    for(const [b,block] of json.document.children.entries()){
       let scope='body:block:'+(b+1);
       if(block.type==='paragraph')push(scope+':paragraph',text(block));
       if(block.type==='table'){
          for(const [r,row] of (data(block,'table')?.rows??[]).entries())
             for(const [c,cell] of (data(row,'tableRow')?.cells??[]).entries())
               push(scope+':row:'+(r+1)+':column:'+(c+1),(data(cell,'tableCell')?.children??[]).map(text).filter(Boolean).join(' '));
       }
    }

    return rows;
  }
}

module.exports = {readWordBody};
