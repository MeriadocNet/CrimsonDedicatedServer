// SPDX-License-Identifier: GPL-3.0-only
// 4090 R5: owned mercenary, not the original player, sends Damiane movement.
bool party_header(const Bytes& b,uint32_t owner,unsigned kind,unsigned model) {
    return owner && b.size()>=39 && b[0]==9 && !b[1] && !b[2] &&
           13u+b[11]+256u*b[12]==b.size() && b[13]==kind &&
           u32_at(b,3)==owner && u32_at(b,18)==owner && u32_at(b,35)==model;
}
bool party_model_copy(Bytes& user,Bytes& body,uint32_t owner,uint32_t actor) {
    if (!party_header(user,owner,1,1) || !actor || u32_at(user,14)!=actor) return false;
    const auto f=character_no::find(user,body);
    if (!f.ok || f.user_at!=0x17 || f.body_base+39>body.size() ||
        f.second_at<39 || std::memcmp(body.data()+f.body_base,user.data(),39)!=0) return false;
    const uint32_t model=4;
    for(auto p:{user.data(),body.data()+f.body_base}) std::memcpy(p+35,&model,4);
    return true;
}
struct PartySelection {
    uint32_t owned=0,selector=0,expected=0;
    uint64_t started=0;
    void select(uint32_t id,uint64_t now) {
        selector=(id==1 || id==4) ? id : 0;
        started=now; expected=0;
    }
    void begin(uint64_t now) {
        expected=now-started<=10000 ? selector : 0;
        selector=0;
    }
    bool confirm(unsigned role,uint32_t& key) {
        if ((role==1 && expected==1) || (role==2 && expected==4 && owned)) {
            key=role==2 ? owned : 0;
            expected=0;
            return true;
        }
        return false;
    }
};
