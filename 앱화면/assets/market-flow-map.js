/* Published administrative boundaries; no external map SDK or network tile load. */
(() => {
  const NS = 'http://www.w3.org/2000/svg';
  class FlowBoundaryMap {
    constructor(container, onSelect) {
      this.container = container;
      this.onSelect = onSelect;
      this.pointers = new Map();
      this.svg = document.createElementNS(NS, 'svg');
      this.svg.setAttribute('role', 'img');
      this.svg.setAttribute('aria-label', '행정구역 지도. 드래그로 이동하고 더하기·빼기 버튼으로 확대·축소할 수 있어요.');
      this.svg.setAttribute('tabindex', '0');
      this.svg.classList.add('flow-boundary-svg');
      container.replaceChildren(this.svg);
      this.controls = document.createElement('div');
      this.controls.className = 'flow-boundary-controls';
      this.controls.innerHTML = '<button type="button" data-map-zoom="1.35" aria-label="지도 확대">+</button><button type="button" data-map-zoom="0.74" aria-label="지도 축소">−</button><button type="button" data-map-reset aria-label="선택 지역에 지도 맞추기">맞춤</button>';
      container.append(this.controls);
      this.controls.addEventListener('click', event => {
        const button = event.target.closest('button');
        if (!button) return;
        if (button.hasAttribute('data-map-reset')) this.reset();
        else this.zoom(Number(button.dataset.mapZoom));
      });
      this.svg.addEventListener('wheel', event => { event.preventDefault(); this.zoom(event.deltaY < 0 ? 1.15 : 1 / 1.15, event.clientX, event.clientY); }, { passive:false });
      this.svg.addEventListener('pointerdown', event => {
        if (event.button !== 0) return;
        this.svg.setPointerCapture(event.pointerId);
        this.pointers.set(event.pointerId, { x:event.clientX, y:event.clientY });
        this.dragged = false;
        this.totalMovement = 0;
      });
      this.svg.addEventListener('pointermove', event => this.move(event));
      const release = event => {
        const selected = event.type === 'pointerup' && this.pointers.size === 1 && !this.dragged;
        this.pointers.delete(event.pointerId);
        if (this.svg.hasPointerCapture(event.pointerId)) this.svg.releasePointerCapture(event.pointerId);
        if (selected) {
          const element = document.elementFromPoint(event.clientX, event.clientY);
          const region = element?.closest('[data-flow-map-region]')?.getAttribute('data-flow-map-region');
          if (region) this.onSelect?.(region);
        }
      };
      this.svg.addEventListener('pointerup', release);
      this.svg.addEventListener('pointercancel', release);
      this.svg.addEventListener('lostpointercapture', event => this.pointers.delete(event.pointerId));
      this.svg.addEventListener('keydown', event => {
        if (!this.view) return;
        const moves = { ArrowLeft:[-.08,0], ArrowRight:[.08,0], ArrowUp:[0,-.08], ArrowDown:[0,.08] };
        if (moves[event.key]) { event.preventDefault(); this.view[0] += this.view[2] * moves[event.key][0]; this.view[1] += this.view[3] * moves[event.key][1]; this.paint(); }
        if (['+','=','-','Home'].includes(event.key)) { event.preventDefault(); event.key === 'Home' ? this.reset() : this.zoom(event.key === '-' ? 1 / 1.35 : 1.35); }
      });
      this.resize = new ResizeObserver(() => this.relayout());
      this.resize.observe(container);
    }
    async load() {
      const response = await fetch('/assets/market-flow-boundaries.json');
      if (!response.ok) throw new Error('행정구역 경계를 불러오지 못했어요.');
      const data = await response.json();
      if (!Array.isArray(data.features) || !data.features.length) throw new Error('행정구역 경계 자료가 비어 있어요.');
      this.data = data;
      this.source = data.source;
      return this;
    }
    bounds(features) {
      return [Math.min(...features.map(f => f.bounds[0])), Math.min(...features.map(f => f.bounds[1])), Math.max(...features.map(f => f.bounds[2])), Math.max(...features.map(f => f.bounds[3]))];
    }
    render(route) {
      if (!this.data || !route?.nodes?.length) return;
      this.route = route;
      const names = route.nodes.map(n => n.name);
      const selected = this.data.features.filter(f => names.includes(f.name));
      const frame = names.every(name => this.data.features.some(f => f.name === name && f.province === '11'))
        ? this.data.features.filter(f => f.province === '11') : selected;
      if (!frame.length) throw new Error('선택한 지역의 경계를 확인하지 못했어요.');
      const [x1,y1,x2,y2] = this.bounds(frame);
      const width = Math.max(50, (x2-x1)*1.23), height = Math.max(50, (y2-y1)*1.23);
      const id = route.id || names.join('|');
      if (this.routeId !== id) { this.routeId = id; this.base = [(x1+x2-width)/2,(y1+y2-height)/2,width,height]; this.reset(); }
      else this.paint();
    }
    reset() {
      if (!this.base) return;
      const ratio = Math.max(1,this.container.clientWidth) / Math.max(1,this.container.clientHeight);
      let [x,y,w,h] = this.base;
      if (w/h < ratio) { const n=h*ratio; x-=(n-w)/2; w=n; }
      else { const n=w/ratio; y-=(n-h)/2; h=n; }
      this.view = [x,y,w,h]; this.home = [...this.view]; this.paint();
    }
    relayout() {
      if (!this.view || !this.container.clientWidth) return;
      const ratio = this.container.clientWidth / Math.max(1,this.container.clientHeight);
      const nextHeight=this.view[2]/ratio;
      this.view[1]-=(nextHeight-this.view[3])/2; this.view[3]=nextHeight;
      this.paint();
    }
    zoom(factor, clientX, clientY) {
      if (!this.view || !this.home) return;
      const [x,y,w,h] = this.view, rect=this.svg.getBoundingClientRect();
      const rx=clientX == null ? .5 : Math.max(0,Math.min(1,(clientX-rect.left)/rect.width));
      const ry=clientY == null ? .5 : Math.max(0,Math.min(1,(clientY-rect.top)/rect.height));
      const next=Math.max(this.home[2]/12,Math.min(this.home[2]*3,w/factor)), actual=next/w;
      this.view=[x+w*rx-next*rx,y+h*ry-h*actual*ry,next,h*actual]; this.paint();
    }
    move(event) {
      if (!this.pointers.has(event.pointerId) || !this.view) return;
      const old=[...this.pointers.values()], previous=this.pointers.get(event.pointerId);
      this.pointers.set(event.pointerId,{x:event.clientX,y:event.clientY});
      const next=[...this.pointers.values()];
      const dx=event.clientX-previous.x, dy=event.clientY-previous.y;
      this.totalMovement+=Math.hypot(dx,dy);
      if (this.totalMovement>5 || next.length>1) this.dragged=true;
      const rect=this.svg.getBoundingClientRect();
      if (next.length===2) {
        const before=Math.hypot(old[0].x-old[1].x,old[0].y-old[1].y);
        const after=Math.hypot(next[0].x-next[1].x,next[0].y-next[1].y);
        if (before>1 && after>1) this.zoom(after/before,(next[0].x+next[1].x)/2,(next[0].y+next[1].y)/2);
      }
      this.view[0]-=dx*this.view[2]/Math.max(1,rect.width)/(next.length>1?2:1);
      this.view[1]-=dy*this.view[3]/Math.max(1,rect.height)/(next.length>1?2:1);
      this.paint();
    }
    paint() {
      if (!this.view || !this.route || !this.container.clientWidth) return;
      const names=this.route.nodes.map(n=>n.name), [x,y,w,h]=this.view;
      this.svg.setAttribute('viewBox',this.view.join(' '));
      const unit=w/this.container.clientWidth;
      const selected=this.data.features.filter(f=>names.includes(f.name));
      const points=names.map(name=>{const parts=selected.filter(f=>f.name===name);if (!parts.length)return null; const b=this.bounds(parts);return [(b[0]+b[2])/2,(b[1]+b[3])/2];});
      const districts=this.data.features.map(f=>{const stage=names.indexOf(f.name);return '<path class="flow-boundary-area'+(stage<0?'':' is-stage-'+stage)+'" data-flow-map-region="'+f.name+'" d="'+f.d+'"><title>'+f.name+'</title></path>';}).join('');
      const route=Number(this.route.historicalPattern?.distinctSequenceCount || 0)>0 && points.every(Boolean)?'<polyline class="flow-boundary-route" fill="none" points="'+points.map(p=>p.join(',')).join(' ')+'"/>':'';
      const marks=points.map((point,i)=>{if (!point)return '';const [px,py]=point;const dot='<circle class="flow-boundary-dot" cx="'+px+'" cy="'+py+'" r="'+4*unit+'"/>';if(this.container.clientWidth<400&&i<2)return dot;
        const label=names[i], font=13*unit, labelWidth=(label.length*13+22)*unit;
        let lx=px+([48,-57,54][i])*unit,ly=py+([23,8,-24][i])*unit;
        lx=Math.max(x+labelWidth/2+5*unit,Math.min(x+w-labelWidth/2-5*unit,lx));ly=Math.max(y+20*unit,Math.min(y+h-20*unit,ly));
        return dot+'<line class="flow-boundary-leader" x1="'+px+'" y1="'+py+'" x2="'+lx+'" y2="'+ly+'"/><rect class="flow-boundary-label-bg" x="'+(lx-labelWidth/2)+'" y="'+(ly-15*unit)+'" width="'+labelWidth+'" height="'+30*unit+'" rx="'+15*unit+'"/><text class="flow-boundary-label" x="'+lx+'" y="'+(ly+4.5*unit)+'" font-size="'+font+'" text-anchor="middle">'+label+'</text>';
      }).join('');
      this.svg.innerHTML=districts+'<g class="flow-boundary-marks">'+route+marks+'</g>';
    }
  }
  window.ZippickFlowBoundaryMap=FlowBoundaryMap;
})();
