const names:Record<string,string>={'SKU-A100':'桌面收纳架','SKU-A200':'厨房硅胶垫','SKU-A300':'宠物牵引绳','SKU-A400':'旅行收纳袋','SKU-A500':'水杯配件套装'};

export function ProductThumb({code,size=32}:{code?:string|null;size?:number}) {
  if(!code||!Object.hasOwn(names,code))return null;
  return <img src={`/products/${code}.webp`} alt="" title={`${names[code]} · 演示图`}
    style={{display:'inline-block',width:size,height:size,verticalAlign:'middle',marginRight:6,borderRadius:5,objectFit:'contain'}}/>;
}
