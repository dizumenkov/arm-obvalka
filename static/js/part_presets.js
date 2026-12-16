/* Saved part assignments per material UID and exact number of places.
   Client-side preferences only: no changes to accounting journals or 1C data. */
(function (root) {
    'use strict';
    const STORAGE_KEY='arm-obvalka.part-compositions.v1';
    const MAX_PRESETS=1000;
    const validKey=(material,places)=>typeof material==='string'&&material.length>0&&material.length<=300&&
        Number.isInteger(places)&&places>=1&&places<=99;
    const keyOf=(material,places)=>JSON.stringify([material,places]);

    function createPartPresetStore(storage) {
        const entries=new Map();
        const validStoredValues=(values,places)=>Array.isArray(values)&&values.length===places&&
            values.every(v=>typeof v==='string'&&v.length>0&&v.length<=256);
        function persist() {
            if(!storage)return;
            try {
                storage.setItem(STORAGE_KEY,JSON.stringify({version:1,entries:[...entries]}));
            } catch (_) { /* Private/disabled/full storage: retain presets for this session. */ }
        }
        if(storage){
            try {
                const saved=JSON.parse(storage.getItem(STORAGE_KEY)||'null');
                if(saved?.version===1&&Array.isArray(saved.entries)){
                    for(const pair of saved.entries.slice(-MAX_PRESETS)){
                        if(!Array.isArray(pair)||pair.length!==2)continue;
                        const [key,values]=pair;
                        if(typeof key!=='string')continue;
                        let decoded;
                        try{decoded=JSON.parse(key)}catch(_){continue}
                        if(!Array.isArray(decoded)||decoded.length!==2||
                           !validKey(decoded[0],decoded[1])||!validStoredValues(values,decoded[1]))continue;
                        entries.set(key,[...values]);
                    }
                }
            }catch(_){}
        }
        function get(material,places,options) {
            if(!validKey(material,places)||!Array.isArray(options))return null;
            const values=entries.get(keyOf(material,places));
            if(!values||!validStoredValues(values,places))return null;
            const allowed=new Set(options);
            return values.every(v=>allowed.has(v))?[...values]:null;
        }
        function set(material,places,values,options) {
            if(!validKey(material,places)||!validStoredValues(values,places)||!Array.isArray(options))return false;
            const allowed=new Set(options);
            if(!values.every(v=>allowed.has(v)))return false;
            const key=keyOf(material,places);
            entries.delete(key);
            entries.set(key,[...values]);
            if(entries.size>MAX_PRESETS)entries.delete(entries.keys().next().value);
            persist();
            return true;
        }
        return {get,set};
    }
    let storage=null;
    try {storage=root.localStorage||null}catch(_){}
    root.armPartPresets=createPartPresetStore(storage);
    if(typeof module==='object'&&module.exports)module.exports={createPartPresetStore,STORAGE_KEY};
})(typeof window!=='undefined'?window:globalThis);
